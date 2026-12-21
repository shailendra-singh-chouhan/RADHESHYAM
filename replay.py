"""
GOAT PRO — परख-प्रयोगशाला (replay lab)

Replays the last few trading days, minute by minute, through the SAME code the server
runs live: strategy.compute_real_signal() for the engine (every 3 minutes, with the
day's opening range) and virtual.on_signal() / virtual.on_price() for the five virtual
accounts (4 price checks a minute, like the 15-second poller). Each day is replayed
twice — with the live rules and with one other rule set (a candidate, or the previous
rules after a change) — and each replay has its own throw-away in-memory database, so
the live accounts are never touched.

Why: on 21 Dec 2026 rules were changed in the middle of the day after three losing
trades, without testing; a replay later showed the change hardly helped. From now on a
rule change goes live only after it has done better here over several days.

Honest limits: option prices are Black-Scholes estimates with that day's opening India
VIX; one price path per minute (open, low/high, close) stands in for the 15-second
polls; every day starts from fresh balances; Yahoo gives 1-minute data for about the
last 7 calendar days only. Nothing here is advice to buy or sell anything.

Runs by itself once a day after 15:55 IST, and on POST /api/lab/run outside market
hours (never between 9:00 and 15:35 on a weekday, so the live engine keeps the CPU).
"""

import datetime as dt
import json
import logging
import threading
import time

import yfinance as yf
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import config
from config import IST
import virtual
from models import Base, LabRun, VirtualAccount, VirtualTrade

logger = logging.getLogger(__name__)

DAYS = 5                   # trading days to replay
PHASE = 1                  # which minute of each 3-minute engine cycle the check falls on
REPORT_MINUTES = 30        # report card: was NIFTY on the signal's side this long after it?
AUTO_AFTER = (15, 55)      # daily run, after the 15:50 brief
QUIET_FROM, QUIET_UNTIL = dt.time(9, 0), dt.time(15, 35)   # no lab runs in this window on weekdays
MIN_GAP_S = 15 * 60        # manual runs at most every 15 minutes
KEEP_RUNS = 30
OPEN_SEC = (9 * 60 + 15) * 60
CLOSE_SEC = (15 * 60 + 30) * 60

# The rule set compared with the live one. role "candidate": not live yet, adopted only
# if it does better here; role "previous": the rules that were live before the last change.
# 22 Dec 2026: the first candidate (entry 5/6, 20-min cool-down, no chasing) passed over
# 15–21 Dec and went live; the next candidate is the cheaper strike for small accounts —
# on 16 and 17 Dec the ₹10K account could not pay for even 1 ATM lot (premium × 65).
ALT = {
    "key": "alt",
    "role": "candidate",
    "label": {"hi": "नए नियम (परख में)", "en": "Candidate rules"},
    "rules": {"otm_steps": 3},
    "about": {"hi": "1 ATM लॉट का पैसा न हो तो 3 strike तक सस्ता (OTM) ऑप्शन — छोटे खाते के लिए",
              "en": "if there is too little cash for 1 ATM lot, a cheaper OTM option up to 3 strikes away — for small accounts"},
}
LIVE = {"key": "live", "role": "live", "label": {"hi": "अभी के नियम", "en": "Live rules"}, "rules": {}, "about": None}

_state = {"running": False, "trigger": None, "started_at": None, "started_ts": 0.0, "step": None,
          "error": None, "finished_at": None}
_state_lock = threading.Lock()
_last_auto_day = None


# ─── Data ───────────────────────────────────────────────────────────
def fetch_days(n_days=DAYS, now=None):
    """[(date, candles, vix)] for the last n full NIFTY sessions in Yahoo's 1-minute data.
    candles: [(seconds_since_midnight, o, h, l, c), ...] from 9:15 to 15:30 IST."""
    now = now or config.get_ist_now()
    hist = yf.Ticker(config.SYMBOLS.get("nifty", "^NSEI")).history(period="7d", interval="1m")
    by_day = {}
    for idx, row in hist.iterrows():
        t = idx.tz_convert(IST) if getattr(idx, "tzinfo", None) else IST.localize(idx)
        sec = t.hour * 3600 + t.minute * 60
        if OPEN_SEC <= sec <= CLOSE_SEC:
            by_day.setdefault(t.date(), {})[sec] = (sec, float(row["Open"]), float(row["High"]),
                                                     float(row["Low"]), float(row["Close"]))
    vix = {}
    try:
        vh = yf.Ticker(config.SYMBOLS.get("vix", "^INDIAVIX")).history(period="1mo", interval="1d")
        for idx, row in vh.iterrows():
            d = idx.tz_convert(IST).date() if getattr(idx, "tzinfo", None) else idx.date()
            vix[d] = round(float(row["Open"]), 2)
    except Exception as e:
        logger.error(f"Lab: VIX history error: {e}")
    days = []
    for d in sorted(by_day):
        if d == now.date() and now.time() < dt.time(15, 31):
            continue                                  # today's session is not finished
        candles = [by_day[d][s] for s in sorted(by_day[d])]
        if len(candles) >= 300:                       # full sessions only
            days.append((d, candles, vix.get(d)))
    return days[-n_days:]


# ─── One day ────────────────────────────────────────────────────────
def engine_checks(candles, phase=PHASE):
    """The engine's checks for one day: [(index, signal, spot)], every 3 minutes from the 22nd candle."""
    import strategy
    checks = []
    for i in range(21, len(candles)):
        if (candles[i][0] // 60 - phase) % 3:
            continue
        cs = candles[:i]
        spot = cs[-1][4]
        sig = strategy.compute_real_signal(cs, spot, orb=strategy.orb_range(cs), publish=False)
        checks.append((i, sig, spot))
    return checks


def _at(day, sec):
    return IST.localize(dt.datetime.combine(day, dt.time(sec // 3600, sec // 60 % 60, sec % 60)))


def virtual_day(day, candles, checks, vix, rules):
    """Replay the five virtual accounts for one day with a rule set; fresh balances."""
    R = dict(virtual.RULES)
    R.update(rules or {})
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[VirtualAccount.__table__, VirtualTrade.__table__])
    factory = sessionmaker(bind=engine)
    by_index = {i: (sig, spot) for i, sig, spot in checks}
    try:
        for i in range(21, len(candles)):
            prev = candles[i - 1]
            o = candles[i - 2][4]
            path = (o, prev[3], prev[2], prev[4]) if prev[4] >= o else (o, prev[2], prev[3], prev[4])
            for j, p in enumerate(path):
                virtual.on_price(factory, p, vix, _at(day, prev[0] + 15 * j + 5), rules=R, replay=True)
            if i in by_index:
                sig, spot = by_index[i]
                virtual.on_signal(factory, sig, spot, candles[:i], vix, _at(day, candles[i][0]), rules=R, replay=True)
        last = candles[-1]
        virtual.on_price(factory, last[4], vix, _at(day, last[0] + 50), rules=R, replay=True)
        db = factory()
        try:
            accs = {a.key: a for a in db.query(VirtualAccount).all()}
            trades = db.query(VirtualTrade).order_by(VirtualTrade.id).all()
            out = {"accounts": {}, "m1_trades": []}
            for p in virtual.PROFILES:
                a = accs.get(p["key"])
                mine = [t for t in trades if t.account_key == p["key"]]
                out["accounts"][p["key"]] = {
                    "pnl": round((a.equity if a else p["start"]) - p["start"], 2),
                    "trades": len(mine),
                    "wins": sum(1 for t in mine if (t.pnl_rs or 0) > 0),
                }
            for t in trades:
                if t.account_key == "m1":
                    out["m1_trades"].append({
                        "in": _hhmm(t.entry_ts), "out": _hhmm(t.exit_ts), "direction": t.direction,
                        "name": f"NIFTY {t.strike} {t.opt_type}", "lots": t.lots,
                        "pnl": t.pnl_rs, "reason": t.exit_reason})
            return out
        finally:
            db.close()
    finally:
        engine.dispose()


def _hhmm(ts):
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(IST).strftime("%H:%M")


def report_card(candles, checks, minutes=REPORT_MINUTES):
    """How often NIFTY was on the signal's side `minutes` after each directional signal."""
    by_min = {c[0] // 60: c for c in candles}
    n = right = 0
    pts = 0.0
    counts = {"LONG": 0, "SHORT": 0, "WAIT": 0, "NO_DATA": 0}
    flips, last = 0, None
    for i, sig, spot in checks:
        s = sig.get("signal", "WAIT")
        counts[s if s in counts else "WAIT"] += 1
        if s not in ("LONG", "SHORT"):
            continue
        if last and s != last:
            flips += 1
        last = s
        later = by_min.get(candles[i][0] // 60 + minutes - 1)
        if not later:
            continue
        gain = (later[4] - spot) if s == "LONG" else (spot - later[4])
        n += 1
        right += gain > 0
        pts += gain
    return {"checks": len(checks), "long": counts["LONG"], "short": counts["SHORT"], "wait": counts["WAIT"],
            "flips": flips, "n": n, "right": right, "pct": round(right / n * 100) if n else None,
            "avg_pts": round(pts / n, 1) if n else None, "minutes": minutes}


# ─── The whole lab ──────────────────────────────────────────────────
def run_lab(days, live=LIVE, alt=ALT, progress=None):
    """Replay `days` ([(date, candles, vix)]) with the live and the other rule set."""
    t0 = time.time()
    out_days = []
    totals = {live["key"]: {p["key"]: 0.0 for p in virtual.PROFILES}, alt["key"]: {p["key"]: 0.0 for p in virtual.PROFILES}}
    for n, (day, candles, vix) in enumerate(days, 1):
        if progress:
            progress(f"{day.isoformat()} ({n}/{len(days)})")
        checks = engine_checks(candles)
        row = {"date": day.isoformat(), "vix": vix,
               "nifty": {"open": round(candles[0][1], 2), "close": round(candles[-1][4], 2),
                         "change": round(candles[-1][4] - candles[0][1], 2),
                         "high": round(max(c[2] for c in candles), 2), "low": round(min(c[3] for c in candles), 2)},
               "report": report_card(candles, checks), "variants": {}}
        for v in (live, alt):
            res = virtual_day(day, candles, checks, vix, v["rules"])
            row["variants"][v["key"]] = res
            for k, a in res["accounts"].items():
                totals[v["key"]][k] = round(totals[v["key"]][k] + a["pnl"], 2)
        out_days.append(row)
    return {
        "version": 1,
        "created_at": config.get_ist_now().isoformat(timespec="seconds"),
        "phase": PHASE,
        "variants": [{k: v[k] for k in ("key", "role", "label", "rules", "about")} for v in (live, alt)],
        "days": out_days,
        "totals": totals,
        "verdict": verdict(out_days, totals, live, alt),
        "elapsed_s": round(time.time() - t0, 1),
        "notes": {
            "hi": "हर दिन नए बैलेंस से · ऑप्शन भाव अनुमानित (Black-Scholes + उस दिन का VIX) · वही कोड जो सर्वर पर लाइव चलता है · सलाह नहीं, परख",
            "en": "Each day starts from fresh balances · option prices estimated (Black-Scholes + that day's VIX) · the same code the server runs live · a test, not advice"},
    }


def verdict(days, totals, live=LIVE, alt=ALT):
    """Did the other rule set do better than the live one? Better in total over all five
    accounts, the smallest (₹10K) account not worse, and — on the days where the two differ
    for the ₹10K account — worse on no more days than better."""
    lk, ak = live["key"], alt["key"]
    better = worse = 0
    for d in days:
        a, b = d["variants"][lk]["accounts"]["m1"]["pnl"], d["variants"][ak]["accounts"]["m1"]["pnl"]
        better += b > a + 1
        worse += b < a - 1
    m1_l, m1_a = totals[lk]["m1"], totals[ak]["m1"]
    m10_l, m10_a = totals[lk]["m10"], totals[ak]["m10"]
    all_l, all_a = sum(totals[lk].values()), sum(totals[ak].values())
    ok = bool(days) and all_a > all_l + 1 and m1_a >= m1_l - 1 and worse <= better
    nd = len(days)
    fmt = lambda x: ("+" if x > 0 else "−" if x < 0 else "") + f"₹{abs(x):,.0f}"
    if alt.get("role") == "previous":
        hi = (f"{'⚠️ पिछले नियम' if ok else '✅ अभी के नियम'} {nd} दिनों में बेहतर रहे — "
              f"₹10K: अभी {fmt(m1_l)} बनाम पिछले {fmt(m1_a)} · ₹4L: अभी {fmt(m10_l)} बनाम पिछले {fmt(m10_a)}")
        en = (f"{'⚠️ The previous rules' if ok else '✅ The live rules'} did better over {nd} days — "
              f"₹10K: live {fmt(m1_l)} vs previous {fmt(m1_a)} · ₹4L: live {fmt(m10_l)} vs previous {fmt(m10_a)}")
    else:
        hi = (f"{'✅ नए नियम पास' if ok else '❌ नए नियम पास नहीं'} ({nd} दिन) — "
              f"₹10K: अभी {fmt(m1_l)} बनाम नए {fmt(m1_a)} · ₹4L: अभी {fmt(m10_l)} बनाम नए {fmt(m10_a)} · "
              f"₹10K में नए नियम {better} दिन बेहतर, {worse} दिन ख़राब")
        en = (f"{'✅ Candidate rules pass' if ok else '❌ Candidate rules do not pass'} ({nd} days) — "
              f"₹10K: live {fmt(m1_l)} vs candidate {fmt(m1_a)} · ₹4L: live {fmt(m10_l)} vs candidate {fmt(m10_a)} · "
              f"₹10K: candidate better on {better} days, worse on {worse}")
    return {"pass": ok, "better_days": better, "worse_days": worse, "hi": hi, "en": en}


# ─── Running it on the server ───────────────────────────────────────
def _quiet(now):
    """True inside market hours on a weekday — the live engine needs the CPU then."""
    return now.weekday() < 5 and QUIET_FROM <= now.time() < QUIET_UNTIL


MESSAGES = {
    "started": {"hi": "▶️ परख शुरू — कुछ मिनट लगेंगे।", "en": "▶️ Replay started — it takes a few minutes."},
    "running": {"hi": "⏳ परख पहले से चल रही है।", "en": "⏳ A replay is already running."},
    "market": {"hi": "⛔ बाज़ार-समय (9:00–15:35) में परख नहीं चलती — engine को पूरा CPU चाहिए।",
               "en": "⛔ No replay during market hours (9:00–15:35) — the live engine needs the CPU."},
    "recent": {"hi": "⏸️ अभी-अभी परख चली थी — 15 मिनट बाद फिर चलाएँ।",
               "en": "⏸️ A replay ran just now — try again in 15 minutes."},
}


def start(db_session_factory, trigger="manual"):
    """Start a lab run in its own thread. Returns (started, reason)."""
    now = config.get_ist_now()
    with _state_lock:
        if _state["running"]:
            return False, "running"
        if _quiet(now):
            return False, "market"
        if trigger == "manual" and time.time() - _state["started_ts"] < MIN_GAP_S:
            return False, "recent"
        _state.update(running=True, trigger=trigger, started_at=now.isoformat(timespec="seconds"),
                      started_ts=time.time(), step="data", error=None)
    threading.Thread(target=_run, args=(db_session_factory, trigger), daemon=True, name="replay_lab").start()
    return True, "started"


def _run(db_session_factory, trigger):
    try:
        days = fetch_days()
        if not days:
            raise RuntimeError("no full NIFTY sessions in Yahoo's 1-minute data")
        payload = run_lab(days, progress=lambda s: _state.update(step=s))
        payload["trigger"] = trigger
        db = db_session_factory()
        try:
            db.add(LabRun(payload=json.dumps(payload, ensure_ascii=False, default=str)))
            db.commit()
            old = db.query(LabRun).order_by(LabRun.id.desc()).offset(KEEP_RUNS).all()
            for r in old:
                db.delete(r)
            db.commit()
        finally:
            db.close()
        logger.info(f"Lab: {len(days)} days replayed in {payload['elapsed_s']} s — {payload['verdict']['en']}")
    except Exception as e:
        logger.error(f"Lab: run failed: {e}")
        _state.update(error=str(e)[:200])
    finally:
        _state.update(running=False, step=None, finished_at=config.get_ist_now().isoformat(timespec="seconds"))


def maybe_run_daily(db_session_factory):
    """Called every indicator cycle: once a weekday after 15:55 IST, unless a run from
    after today's close is already stored (the server may have restarted)."""
    global _last_auto_day
    if not db_session_factory:
        return
    now = config.get_ist_now()
    if now.weekday() >= 5 or _last_auto_day == now.date() or (now.hour, now.minute) < AUTO_AFTER:
        return
    _last_auto_day = now.date()
    db = db_session_factory()
    try:
        row = db.query(LabRun).order_by(LabRun.id.desc()).first()
        if row and row.created_at:
            ts = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=dt.timezone.utc)
            ts = ts.astimezone(IST)
            if ts.date() == now.date() and ts.time() >= QUIET_UNTIL:
                return
    except Exception as e:
        db.rollback()
        logger.error(f"Lab: daily check error: {e}")
    finally:
        db.close()
    start(db_session_factory, "auto")


def latest(db):
    """Newest stored lab result plus what the lab is doing now."""
    status = {k: _state[k] for k in ("running", "trigger", "started_at", "step", "error", "finished_at")}
    status["can_run"] = not _quiet(config.get_ist_now())
    row = db.query(LabRun).order_by(LabRun.id.desc()).first()
    result = None
    if row:
        try:
            result = json.loads(row.payload)
        except Exception:
            result = None
    return {"status": status, "result": result,
            "candidate": {k: ALT[k] for k in ("key", "role", "label", "rules", "about")}}
