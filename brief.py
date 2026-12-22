"""
GOAT PRO — Daily Brief

An educational end-of-day summary of the user's own PAPER trades and of what the
GOAT PRO engine saw during the day. It is built only from:
  * the trades table (paper trades),
  * the virtual_trades table (the five virtual-money accounts of the five virtual accounts),
  * the signal_logs table (every engine check during market hours) — also for the
    engine's report card: was NIFTY on the signal's side 30 minutes later?
  * Yahoo Finance daily candles (NIFTY, BANKNIFTY, INDIA VIX),
  * today's live context already held in strategy.shared_state (FII/DII, PCR, max pain, global).

It never tells anyone to buy or sell anything (SEBI: this is a SaaS tool, not a
signals / research-analyst service). No AI model and no API key is needed:
every sentence comes from fixed rules below, so nothing is invented.

Saved automatically once a day at 15:50 IST (see maybe_build_eod) and on POST
/api/brief/rebuild. GET endpoints only read or build a live preview; they never save.
"""

import json
import logging
import time
import datetime as dt

import yfinance as yf
from sqlalchemy.orm import Session

import config
from config import IST, NIFTY_LOT_SIZE, MAX_DAILY_LOSS, INDICATOR_POLL_INTERVAL
from models import Trade, SignalLog, DailyBrief

logger = logging.getLogger(__name__)

EOD_HOUR, EOD_MINUTE = 15, 50          # after the 15:30-15:40 closing auction + 15:45 matching, so the NIFTY close is final
BRIEF_VERSION = 2                      # 2: virtual accounts + engine report card (22 Dec 2026)
REPORT_MINUTES = 30                    # report card horizon
INDEX_TICKERS = {"nifty": "^NSEI", "banknifty": "^NSEBANK", "vix": "^INDIAVIX"}
LIVE_CACHE_SECONDS = 120

DISCLAIMER = {
    "hi": "यह आपके paper trades और GOAT PRO engine के संकेतों का शैक्षिक सार है — किसी शेयर को ख़रीदने या बेचने की सलाह नहीं।",
    "en": "Educational summary of your paper trades and the GOAT PRO engine's signals — not investment advice or a recommendation to buy or sell any security.",
}

_index_cache = {}        # (ticker, day) -> (fetched_at, data or None)
_live_cache = {}         # day -> (fetched_at, payload)
_last_eod_day = None     # last IST day the EOD job finished (saved or skipped)


# ─── Small helpers ──────────────────────────────────────────────────
def _ist_day(ts):
    """IST calendar day of a stored timestamp. Naive datetimes are treated as UTC."""
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = dt.datetime.fromisoformat(ts)
        except ValueError:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(IST).date()


def _rs(x):
    return round(float(x or 0) * NIFTY_LOT_SIZE, 2)


def _fmt_rs(x):
    sign = "+" if x > 0 else ("−" if x < 0 else "")
    return f"{sign}₹{abs(x):,.0f}"


def _fmt_pts(x):
    sign = "+" if x > 0 else ("−" if x < 0 else "")
    return f"{sign}{abs(x):,.1f}"


def _short_rs(x):
    """10000 -> ₹10K, 150000 -> ₹1.5L, 400000 -> ₹4L."""
    x = float(x or 0)
    if x >= 100000:
        v = x / 100000
        return f"₹{v:.1f}".rstrip("0").rstrip(".") + "L"
    return f"₹{x / 1000:.0f}K"


def _fmt_pct(x):
    sign = "+" if x > 0 else ("−" if x < 0 else "")
    return f"{sign}{abs(x):.2f}%"


# ─── Market data (Yahoo Finance daily candles) ──────────────────────
def _index_day(ticker: str, day: dt.date):
    """Open/high/low/close and change vs previous close for one IST day, or None."""
    key = (ticker, day)
    today = config.get_ist_now().date()
    cached = _index_cache.get(key)
    if cached:
        fetched_at, data = cached
        if day < today or time.time() - fetched_at < LIVE_CACHE_SECONDS:
            return data
    data = None
    try:
        start = day - dt.timedelta(days=10)
        end = day + dt.timedelta(days=1)
        hist = yf.Ticker(ticker).history(start=start.isoformat(), end=end.isoformat(), interval="1d")
        rows = []
        for idx, row in hist.iterrows():
            d = idx.tz_convert(IST).date() if getattr(idx, "tzinfo", None) else idx.date()
            rows.append((d, row))
        for i, (d, row) in enumerate(rows):
            if d == day:
                prev_close = float(rows[i - 1][1]["Close"]) if i > 0 else None
                close = float(row["Close"])
                data = {
                    "open": round(float(row["Open"]), 2),
                    "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2),
                    "close": round(close, 2),
                    "prev_close": round(prev_close, 2) if prev_close else None,
                    "change": round(close - prev_close, 2) if prev_close else None,
                    "change_pct": round((close - prev_close) / prev_close * 100, 2) if prev_close else None,
                }
                break
    except Exception as e:
        logger.error(f"Brief: index data error for {ticker} {day}: {e}")
        return cached[1] if cached else None
    _index_cache[key] = (time.time(), data)
    return data


# ─── Signal log (called by strategy.indicator_poller) ───────────────
def log_signal(db_session_factory, signal: dict, spot: float):
    """Store one engine check. Only during market hours, so the brief counts real checks."""
    if not db_session_factory or config.get_market_status() != "OPEN":
        return
    db = db_session_factory()
    try:
        db.add(SignalLog(
            ts=config.get_ist_now().astimezone(dt.timezone.utc),
            signal=str(signal.get("signal", "WAIT"))[:10],
            confidence=int(signal.get("confidence", 0) or 0),
            spot=float(spot or 0),
            note=str(signal.get("note", ""))[:200],
            data_source=str(signal.get("data_source", ""))[:30],
        ))
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Brief: signal log error: {e}")
    finally:
        db.close()


# ─── Building the brief ─────────────────────────────────────────────
def _trades_for(db: Session, day: dt.date):
    lo = dt.datetime.combine(day - dt.timedelta(days=1), dt.time.min, tzinfo=dt.timezone.utc)
    rows = db.query(Trade).filter(Trade.trade_date >= lo).order_by(Trade.id.asc()).all()
    return [t for t in rows if _ist_day(t.trade_date) == day]


def _signals_for(db: Session, day: dt.date):
    lo = dt.datetime.combine(day - dt.timedelta(days=1), dt.time.min, tzinfo=dt.timezone.utc)
    rows = db.query(SignalLog).filter(SignalLog.ts >= lo).order_by(SignalLog.id.asc()).all()
    return [s for s in rows if _ist_day(s.ts) == day]


def _trade_part(trades):
    closed = [t for t in trades if t.status == "CLOSED"]
    still_open = [t for t in trades if t.status != "CLOSED"]
    wins = [t for t in closed if (t.pnl or 0) > 0]
    losses = [t for t in closed if (t.pnl or 0) < 0]
    pnl_points = round(sum((t.pnl or 0) for t in closed), 2)
    pnl_list = [_rs(t.pnl) for t in closed]
    return {
        "count": len(trades),
        "closed": len(closed),
        "open": len(still_open),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "pnl_points": pnl_points,
        "pnl_rs": _rs(pnl_points),
        "best_rs": max(pnl_list) if pnl_list else None,
        "worst_rs": min(pnl_list) if pnl_list else None,
        "list": [{
            "id": t.id,
            "direction": t.direction,
            "entry": t.entry_price,
            "exit": t.exit_price,
            "pnl_points": t.pnl,
            "pnl_rs": _rs(t.pnl) if t.pnl is not None else None,
            "status": t.status,
            "time": _ist_time(t.trade_date),
        } for t in trades],
    }


def _signal_part(signals):
    counts = {"LONG": 0, "SHORT": 0, "WAIT": 0, "NO_DATA": 0}
    flips, last_dir, first = 0, None, None
    for s in signals:
        sig = s.signal if s.signal in counts else "WAIT"
        counts[sig] += 1
        if sig in ("LONG", "SHORT"):
            if first is None:
                first = {"signal": sig, "time": _ist_time(s.ts), "spot": s.spot, "confidence": s.confidence}
            if last_dir and sig != last_dir:
                flips += 1
            last_dir = sig
    return {
        "samples": len(signals),
        "long": counts["LONG"],
        "short": counts["SHORT"],
        "wait": counts["WAIT"],
        "no_data": counts["NO_DATA"],
        "flips": flips,
        "blind_minutes": round(counts["NO_DATA"] * INDICATOR_POLL_INTERVAL / 60),
        "first_signal": first,
    }


def _aware_utc(ts):
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = dt.datetime.fromisoformat(ts)
        except ValueError:
            return None
    return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)


def _report_card(signals, minutes=REPORT_MINUTES):
    """For each LONG/SHORT check: was NIFTY on that side `minutes` later (next logged check
    at or after that time, within 15 minutes)? Descriptive — it grades the engine, not a trade."""
    pts = [(_aware_utc(s.ts), s.signal, s.spot) for s in signals if s.ts is not None]
    n = right = 0
    total = 0.0
    for k, (ts, sig, spot) in enumerate(pts):
        if sig not in ("LONG", "SHORT") or not spot:
            continue
        target = ts + dt.timedelta(minutes=minutes)
        later = next((x for x in pts[k + 1:] if x[0] >= target and x[2]), None)
        if not later or later[0] - target > dt.timedelta(minutes=15):
            continue
        gain = (later[2] - spot) if sig == "LONG" else (spot - later[2])
        n += 1
        right += gain > 0
        total += gain
    return {"minutes": minutes, "n": n, "right": right,
            "pct": round(right / n * 100) if n else None,
            "avg_pts": round(total / n, 1) if n else None}


def _virtual_part(db: Session, day: dt.date):
    """Today's trades of the five virtual accounts (entered on `day`)."""
    try:
        import virtual
        from models import VirtualTrade
        lo = dt.datetime.combine(day - dt.timedelta(days=1), dt.time.min, tzinfo=dt.timezone.utc)
        rows = [t for t in db.query(VirtualTrade).filter(VirtualTrade.entry_ts >= lo).all()
                if _ist_day(t.entry_ts) == day]
        profiles = virtual.PROFILES
    except Exception as e:
        db.rollback()
        logger.error(f"Brief: virtual part error: {e}")
        return None
    accounts = []
    for p in profiles:
        mine = [t for t in rows if t.account_key == p["key"]]
        closed = [t for t in mine if t.status == "CLOSED"]
        accounts.append({
            "key": p["key"], "stage": p["stage"], "start": p["start"], "label": _short_rs(p["start"]),
            "trades": len(mine), "closed": len(closed), "open": len(mine) - len(closed),
            "wins": sum(1 for t in closed if (t.pnl_rs or 0) > 0),
            "pnl_rs": round(sum((t.pnl_rs or 0) for t in closed), 2),
        })
    return {"trades": len(rows), "accounts": accounts}


def _ist_time(ts):
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = dt.datetime.fromisoformat(ts)
        except ValueError:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(IST).strftime("%H:%M")


def _context_part(day: dt.date):
    """Today's live context from the running engine. Past days have none."""
    if day != config.get_ist_now().date():
        return None
    try:
        import strategy
        s = strategy.shared_state
        inst = s.get("institutional_stats", {}) or {}
        oi = s.get("oi_data", {}) or {}
        gl = s.get("global", {}) or {}
        return {
            "fii_net": inst.get("fii_net"),
            "dii_net": inst.get("dii_net"),
            "pcr": oi.get("pcr"),
            "max_pain": oi.get("max_pain"),
            "oi_source": oi.get("source"),
            "global": {k: gl.get(k) for k in ("nasdaq", "dji", "kospi")},
        }
    except Exception as e:
        logger.error(f"Brief: context error: {e}")
        return None


def _observations(market, tr, sg, risk, ctx, is_live, vp=None, rc=None):
    """Fixed rules → short facts in Hindi and English. Descriptive only, never buy/sell advice."""
    obs = []
    add = lambda hi, en: obs.append({"hi": hi, "en": en})
    nifty = market.get("nifty")
    vix = market.get("vix")

    if not nifty:
        add("इस दिन का NIFTY डेटा नहीं मिला — छुट्टी थी, बाज़ार अभी खुला नहीं, या डेटा-स्रोत बंद था।",
            "No NIFTY data for this day — a holiday, market not open yet, or the data source was down.")
    else:
        day_move = round(nifty["close"] - nifty["open"], 2)
        add(f"NIFTY {nifty['open']:,.0f} पर खुला और {nifty['close']:,.0f} पर रहा (दिन के भीतर {_fmt_pts(day_move)} अंक); "
            f"दायरा {nifty['low']:,.0f}–{nifty['high']:,.0f}।",
            f"NIFTY opened {nifty['open']:,.0f} and {'is at' if is_live else 'closed'} {nifty['close']:,.0f} "
            f"({_fmt_pts(day_move)} pts intraday); range {nifty['low']:,.0f}–{nifty['high']:,.0f}.")

    if tr["closed"]:
        add(f"{tr['closed']} paper trade बंद हुए: {tr['wins']} में लाभ, {tr['losses']} में हानि; कुल {_fmt_rs(tr['pnl_rs'])} ({_fmt_pts(tr['pnl_points'])} अंक)।",
            f"{tr['closed']} paper trades closed: {tr['wins']} won, {tr['losses']} lost; net {_fmt_rs(tr['pnl_rs'])} ({_fmt_pts(tr['pnl_points'])} pts).")
        if nifty:
            day_move = round(nifty["close"] - nifty["open"], 2)
            add(f"तुलना: NIFTY दिन के भीतर {_fmt_pts(day_move)} अंक चला, आपके paper trades ने {_fmt_pts(tr['pnl_points'])} अंक बनाए।",
                f"Comparison: NIFTY moved {_fmt_pts(day_move)} pts intraday; your paper trades made {_fmt_pts(tr['pnl_points'])} pts.")
    if tr["closed"] >= 3 and tr["win_rate"] is not None and tr["win_rate"] < 40:
        add(f"आज जीत-दर {tr['win_rate']:.0f}% रही — हानि वाले trades दोबारा देखने लायक हैं।",
            f"Win rate was {tr['win_rate']:.0f}% today — the losing trades are worth reviewing.")
    if vp and vp["trades"]:
        parts_hi = [f"{a['label']} {_fmt_rs(a['pnl_rs'])} ({a['trades']} सौदे, {a['wins']} जीत)" for a in vp["accounts"]]
        parts_en = [f"{a['label']} {_fmt_rs(a['pnl_rs'])} ({a['trades']} trades, {a['wins']} won)" for a in vp["accounts"]]
        add("आभासी खाते (आज): " + " · ".join(parts_hi) + "।",
            "Virtual accounts (today): " + " · ".join(parts_en) + ".")
        still = sum(a["open"] for a in vp["accounts"])
        if still:
            add(f"{still} आभासी सौदा अभी खुला है।", f"{still} virtual trade(s) still open.")
    if tr["open"]:
        add(f"दिन के अंत में {tr['open']} paper trade खुला रह गया।" if not is_live
            else f"अभी {tr['open']} paper trade खुला है।",
            f"{tr['open']} paper trade was still open at the end of the day." if not is_live
            else f"{tr['open']} paper trade is open right now.")

    directional = sg["long"] + sg["short"]
    if sg["samples"] == 0:
        add("आज engine की कोई जाँच दर्ज नहीं हुई (सर्वर सोया था या बाज़ार बंद)।",
            "No engine checks were recorded today (server asleep or market closed).")
    else:
        add(f"Engine ने {sg['samples']} बार जाँचा: LONG {sg['long']}, SHORT {sg['short']}, WAIT {sg['wait']}, डेटा अधूरा {sg['no_data']} (सुबह 9:36 तक 21 कैंडल जुटने का समय सामान्य है)।",
            f"The engine checked {sg['samples']} times: LONG {sg['long']}, SHORT {sg['short']}, WAIT {sg['wait']}, not enough data {sg['no_data']} (normal until 9:36, while the first 21 candles build up).")
        if sg["first_signal"]:
            f = sg["first_signal"]
            add(f"पहला दिशा-संकेत {f['time']} पर {f['signal']} ({f['confidence']}/6) आया, NIFTY {f['spot']:,.0f} पर।",
                f"First directional signal: {f['signal']} ({f['confidence']}/6) at {f['time']}, NIFTY at {f['spot']:,.0f}.")
        if directional and tr["count"] == 0 and not (vp and vp["trades"]):
            add(f"Engine ने {directional} बार दिशा-संकेत दिया, पर कोई paper trade नहीं लिया गया।",
                f"The engine gave {directional} directional signals, but no paper trade was taken.")
        if rc and rc["n"]:
            add(f"Engine रिपोर्ट-कार्ड: {rc['n']} दिशा-संकेतों में से {rc['right']} ({rc['pct']}%) के {rc['minutes']} मिनट बाद "
                f"NIFTY संकेत की दिशा में था; औसत {_fmt_pts(rc['avg_pts'])} अंक।",
                f"Engine report card: {rc['minutes']} minutes after {rc['n']} directional signals, NIFTY was on the "
                f"signal's side {rc['right']} times ({rc['pct']}%); average {_fmt_pts(rc['avg_pts'])} pts.")
            if rc["n"] >= 10 and rc["pct"] < 45:
                add("आधे से कम संकेत सही निकले — संकेत चाल के बाद आए या दिन दिशाहीन रहा।",
                    "Fewer than half the signals were right — they came after the move, or the day had no direction.")
        if sg["flips"] >= 3:
            add(f"संकेत {sg['flips']} बार LONG↔SHORT पलटे — दिशाहीन (choppy) दिन का लक्षण।",
                f"Signals flipped LONG↔SHORT {sg['flips']} times — a sign of a choppy, directionless day.")
        if sg["blind_minutes"] >= 30:
            add(f"Engine लगभग {sg['blind_minutes']} मिनट बिना डेटा के रहा — डेटा-स्रोत जाँचें।",
                f"The engine ran without data for about {sg['blind_minutes']} minutes — check the data source.")

    if risk["hit"]:
        add(f"दैनिक हानि-सीमा (₹{MAX_DAILY_LOSS:,}) छू गई — नियम के अनुसार आगे के trades रुके।",
            f"The daily loss limit (₹{MAX_DAILY_LOSS:,}) was hit — further trades were blocked by rule.")
    elif risk["used_pct"] >= 70:
        add(f"दैनिक हानि-सीमा का {risk['used_pct']:.0f}% उपयोग हुआ।",
            f"{risk['used_pct']:.0f}% of the daily loss limit was used.")

    if vix and vix.get("change_pct") is not None and abs(vix["change_pct"]) >= 5:
        up = vix["change_pct"] > 0
        add(f"INDIA VIX {_fmt_pct(vix['change_pct'])} {'बढ़ा — उतार-चढ़ाव बढ़ा' if up else 'घटा — उतार-चढ़ाव घटा'}।",
            f"INDIA VIX {'rose' if up else 'fell'} {_fmt_pct(vix['change_pct'])} — volatility {'up' if up else 'down'}.")

    if ctx:
        fii, dii = ctx.get("fii_net"), ctx.get("dii_net")
        if fii or dii:
            add(f"संस्थागत (NSE): FII शुद्ध {fii or 0:,.0f} करोड़, DII शुद्ध {dii or 0:,.0f} करोड़।",
                f"Institutions (NSE): FII net {fii or 0:,.0f} cr, DII net {dii or 0:,.0f} cr.")
    return obs


def build_brief(db: Session, day: dt.date) -> dict:
    """Build the brief for one IST day. Pure read: saves nothing."""
    now = config.get_ist_now()
    day_is_today = day == now.date()
    eod_time = now.replace(hour=EOD_HOUR, minute=EOD_MINUTE, second=0, microsecond=0)
    kind = "live" if (day_is_today and now < eod_time) else "eod"

    market = {name: _index_day(t, day) for name, t in INDEX_TICKERS.items()}
    tr = _trade_part(_trades_for(db, day))
    sigs = _signals_for(db, day)
    sg = _signal_part(sigs)
    used_pct = round(min(100.0, max(0.0, -tr["pnl_rs"]) / MAX_DAILY_LOSS * 100), 1) if MAX_DAILY_LOSS else 0.0
    risk = {"day_pnl_rs": tr["pnl_rs"], "limit_rs": MAX_DAILY_LOSS, "used_pct": used_pct,
            "hit": tr["pnl_rs"] <= -MAX_DAILY_LOSS}
    ctx = _context_part(day)
    vp = _virtual_part(db, day)
    rc = _report_card(sigs)
    nifty = market.get("nifty")
    levels = {
        "day_high": nifty["high"] if nifty else None,
        "day_low": nifty["low"] if nifty else None,
        "close": nifty["close"] if nifty else None,
        "max_pain": (ctx or {}).get("max_pain"),
    }

    n_part_hi = (f"NIFTY {_fmt_pct(nifty['change_pct'])} ({_fmt_pts(nifty['change'])} अंक)"
                 if nifty and nifty.get("change_pct") is not None else "NIFTY डेटा नहीं")
    n_part_en = (f"NIFTY {_fmt_pct(nifty['change_pct'])} ({_fmt_pts(nifty['change'])} pts)"
                 if nifty and nifty.get("change_pct") is not None else "NIFTY data unavailable")
    wr = f"{tr['win_rate']:.0f}%" if tr["win_rate"] is not None else "—"
    m1 = vp["accounts"][0] if vp and vp["trades"] and vp["accounts"] else None
    if tr["count"] == 0 and m1:
        headline = {
            "hi": f"{n_part_hi} · आभासी {m1['label']} खाता {_fmt_rs(m1['pnl_rs'])} ({m1['trades']} सौदे, {m1['wins']} जीत)",
            "en": f"{n_part_en} · Virtual {m1['label']} account {_fmt_rs(m1['pnl_rs'])} ({m1['trades']} trades, {m1['wins']} won)",
        }
    else:
        headline = {
            "hi": f"{n_part_hi} · Paper P&L {_fmt_rs(tr['pnl_rs'])} · {tr['closed']} ट्रेड · जीत-दर {wr}",
            "en": f"{n_part_en} · Paper P&L {_fmt_rs(tr['pnl_rs'])} · {tr['closed']} trade{'' if tr['closed'] == 1 else 's'} · win rate {wr}",
        }
    if rc["n"]:
        headline["hi"] += f" · संकेत {rc['pct']}% सही"
        headline["en"] += f" · signals {rc['pct']}% right"

    return {
        "version": BRIEF_VERSION,
        "date": day.isoformat(),
        "kind": kind,
        "generated_at": now.isoformat(),
        "headline": headline,
        "market": market,
        "trades": tr,
        "signals": sg,
        "virtual": vp,
        "report": rc,
        "vs_index": {
            "index_points": round(nifty["close"] - nifty["open"], 2) if nifty else None,
            "paper_points": tr["pnl_points"],
        },
        "risk": risk,
        "context": ctx,
        "levels": levels,
        "observations": _observations(market, tr, sg, risk, ctx, kind == "live", vp, rc),
        "disclaimer": DISCLAIMER,
        "source": "GOAT PRO trades + virtual accounts + signal log + Yahoo Finance daily candles",
    }


# ─── Storage ────────────────────────────────────────────────────────
def load_brief(db: Session, day: dt.date):
    row = db.query(DailyBrief).filter(DailyBrief.brief_date == day).first()
    if not row:
        return None
    try:
        data = json.loads(row.payload)
        data["stored"] = True
        return data
    except Exception:
        return None


def save_brief(db: Session, day: dt.date, payload: dict) -> dict:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    row = db.query(DailyBrief).filter(DailyBrief.brief_date == day).first()
    if row:
        row.payload = text
    else:
        db.add(DailyBrief(brief_date=day, payload=text))
    db.commit()
    payload = dict(payload)
    payload["stored"] = True
    return payload


def get_brief(db: Session, day: dt.date) -> dict:
    """Saved brief if there is one, else a freshly built one (not saved). Today's live
    preview is cached for two minutes so a busy dashboard does not hammer Yahoo."""
    stored = load_brief(db, day)
    if stored:
        return stored
    cached = _live_cache.get(day)
    if cached and time.time() - cached[0] < LIVE_CACHE_SECONDS:
        return cached[1]
    payload = build_brief(db, day)
    payload["stored"] = False
    _live_cache[day] = (time.time(), payload)
    return payload


def list_briefs(db: Session, limit: int = 30):
    rows = db.query(DailyBrief).order_by(DailyBrief.brief_date.desc()).limit(max(1, min(limit, 365))).all()
    out = []
    for r in rows:
        try:
            p = json.loads(r.payload)
            out.append({"date": r.brief_date.isoformat(), "headline": p.get("headline"),
                        "pnl_rs": p.get("trades", {}).get("pnl_rs"),
                        "closed": p.get("trades", {}).get("closed"),
                        "win_rate": p.get("trades", {}).get("win_rate")})
        except Exception:
            out.append({"date": r.brief_date.isoformat()})
    return out


def maybe_build_eod(db_session_factory):
    """Called every indicator cycle. After 15:50 IST on a weekday, build and save the
    day's brief once (again if today's saved one is an older format). Days with no market
    data and no trades are skipped, not saved."""
    global _last_eod_day
    if not db_session_factory:
        return
    now = config.get_ist_now()
    day = now.date()
    if now.weekday() >= 5 or _last_eod_day == day:
        return
    if (now.hour, now.minute) < (EOD_HOUR, EOD_MINUTE):
        return
    db = db_session_factory()
    try:
        stored = load_brief(db, day)
        if stored and int(stored.get("version") or 1) >= BRIEF_VERSION:
            _last_eod_day = day
            return                           # an older-format brief of today is rebuilt once
        payload = build_brief(db, day)
        if not payload["market"].get("nifty") and payload["trades"]["count"] == 0:
            logger.info(f"Brief: {day} skipped (no market data, no trades)")
        else:
            save_brief(db, day, payload)
            _live_cache.pop(day, None)
            logger.info(f"Brief: saved for {day}")
        _last_eod_day = day
    except Exception as e:
        db.rollback()
        logger.error(f"Brief: EOD build error: {e}")
    finally:
        db.close()
