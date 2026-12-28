"""
GOAT PRO — इंडिकेटर और परिस्थिति (which indicator works in which situation)

Three records, none of them counted by days:

1. CHECKS — at every engine check (3 minutes) each indicator's own vote (up / down / nothing),
   the market situation, and where NIFTY was 30 minutes later.
2. INDICATOR ACCOUNTS — one virtual ₹25,000 account per indicator. Each trades only its own
   indicator's fresh signals (1 ATM lot, same stop for all), so a loss has one clear owner.
   Every closed trade gets a cause: wrong direction, profit given back, or time and costs.
3. REGISTER — when an account can no longer pay for one lot, the user adds his own money
   (virtual, as if from his bank: 25/50/100% of the start), and the
   register says how much, and what had failed since the last refill. The five plan accounts
   use the same register.

Virtual money, estimated option prices, educational. Nothing is ever deleted.
"""

import datetime as dt
import json
import logging
import threading
import time
from collections import defaultdict

import config
import filters
import virtual
from config import IST, NIFTY_LOT_SIZE
from models import IndicatorAccount, IndicatorCheck, IndicatorTrade, Refill

logger = logging.getLogger(__name__)

INDICATORS = {
    "orb": ("ORB (पहले 15 मिनट की रेंज)", "ORB (first 15 minutes)"),
    "hour": ("पहले घंटे की रेंज", "First-hour range"),
    "vwap": ("VWAP (दिन का औसत)", "VWAP (day's average)"),
    "ema": ("EMA 9/21", "EMA 9/21"),
    "rsi": ("RSI", "RSI"),
    "macd": ("MACD", "MACD"),
    "supertrend": ("Supertrend", "Supertrend"),
    "prevday": ("कल का हाई-लो", "Previous day's high/low"),
    "bnf": ("BankNifty का साथ", "BankNifty agreement"),
}
OTHERS = {"banknifty": ("BankNifty पर", "On BankNifty"), "sensex": ("Sensex पर", "On Sensex")}   # recorded, not traded
LATE_FEEDS = {"sensex": 25 * 60}   # Yahoo's BSE prices come 15 minutes late; older than this = a stuck feed
FULL_DAY = 100                     # a full session has 110-120 checks
_gap_day = None
SITUATIONS = {
    "morning": ("सुबह (11 बजे तक)", "Morning (till 11:00)"), "midday": ("दोपहर (11 से 1)", "Midday (11:00–13:00)"),
    "afternoon": ("1 बजे के बाद", "After 13:00"),
    "trending": ("एकतरफ़ा चाल", "One-way move"), "choppy": ("उलझा बाज़ार", "Choppy"),
    "day_up": ("बड़ा रुझान ऊपर", "Daily trend up"), "day_down": ("बड़ा रुझान नीचे", "Daily trend down"),
    "expiry": ("एक्सपायरी का दिन", "Expiry day"), "gap": ("बड़े गैप से खुला", "Opened with a big gap"),
    "vix_low": ("कम डर (VIX 14 से नीचे)", "Low VIX (under 14)"), "vix_high": ("ज़्यादा डर (VIX 14 या ऊपर)", "Higher VIX (14 or more)"),
}
CAUSES = {
    "win": ("मुनाफ़ा", "profit"),
    "wrong": ("इंडिकेटर ने ग़लत दिशा बताई", "the indicator pointed the wrong way"),
    "gave_back": ("दिशा सही थी, पर मुनाफ़ा लौट गया", "right at first, then the gain was given back"),
    "decay": ("NIFTY उल्टा नहीं गया, पर समय और खर्च खा गए", "NIFTY did not go against it; time and costs took it"),
    "price": ("घाटा नहीं हुआ था, 1 लॉट महँगा हो गया", "no loss, one lot simply costs more"),
}
EXITS = {"flip": ("इंडिकेटर पलटा", "indicator flipped"), "sl": ("स्टॉप-लॉस", "stop-loss"),
         "time": ("समय पूरा", "end of the day"), "stale": ("पिछले दिन का सौदा", "left from an earlier day")}
START = 25000.0
AHEAD_S = 1800
STOP_ADR = 0.25
NEED_PTS = 7.0             # rough NIFTY move a 30-minute ATM option trade needs to pay its costs and decay
MIN_N = 100
MIN_SESSIONS = 5           # 100 checks of one single session are one event, not 100: no mark below this many
_lock = threading.Lock()
_cache = {"at": 0.0, "data": None}


# ─── What the indicators say, and the situation ─────────────────────
def votes(signal, spot, trade_signal, ctx=None, bnf=0):
    """{indicator: +1 up / -1 down / 0 nothing} from the engine check."""
    v = {k: int(x) for k, x in ((signal or {}).get("votes") or {}).items()}
    t = (trade_signal or {}).get("values") or {}
    v["hour"] = 1 if spot > t.get("range_high", 9e9) else -1 if spot < t.get("range_low", 0) else 0
    if ctx and ctx.get("ph"):
        v["prevday"] = 1 if spot > ctx["ph"] else -1 if spot < ctx["pl"] else 0
    v["bnf"] = bnf
    return {k: v.get(k, 0) for k in INDICATORS}


def bnf_vote(candles):
    """BankNifty above (+1) or below (-1) its own day's average, clearly (0.05%)."""
    if not candles or len(candles) < 21:
        return 0
    avg = sum((c[2] + c[3] + c[4]) / 3 for c in candles) / len(candles)
    gap = candles[-1][4] / avg - 1
    return 1 if gap > 0.0005 else -1 if gap < -0.0005 else 0


def situation(candles, ctx, vix, day):
    """Tags that describe the market now, from candles known at this moment."""
    sec = candles[-1][0] + 60
    tags = ["morning" if sec < 39600 else "midday" if sec < 46800 else "afternoon"]
    closes = [c[4] for c in candles[-61:]][::5]
    path = sum(abs(b - a) for a, b in zip(closes, closes[1:]))
    if len(closes) >= 6 and path:
        tags.append("trending" if abs(closes[-1] - closes[0]) / path >= 0.4 else "choppy")
    if ctx:
        tags.append("day_up" if ctx["pc"] > ctx["ema20"] else "day_down")
        if abs(candles[0][1] - ctx["pc"]) >= 0.4 * ctx["adr"]:
            tags.append("gap")
    if virtual.next_expiry(IST.localize(dt.datetime.combine(day, dt.time(9, 15)))) == day:
        tags.append("expiry")
    if vix:
        tags.append("vix_low" if vix < 14 else "vix_high")
    return tags


# ─── Refills ────────────────────────────────────────────────────────
def cause_of(t):
    """Why a closed trade ended as it did."""
    if (t.pnl_rs or 0) > 0:
        return "win"
    side = 1 if t.direction == "LONG" else -1
    if (t.best_index - t.entry_index) * side >= t.risk_pts * 0.75:
        return "gave_back"
    return "wrong" if (t.exit_index - t.entry_index) * side < 0 else "decay"


def _refill(db, kind, key, acc, need, now, trades):
    """Add the user's own money, just enough of a step (virtual.topup) for one lot, and write why."""
    last = db.query(Refill).filter(Refill.kind == kind, Refill.account_key == key).order_by(Refill.id.desc()).first()
    if last:
        since = virtual._aware(last.ts)
        trades = [t for t in trades if virtual._aware(t.entry_ts) >= since]
    closed = [t for t in trades if t.status == "CLOSED"]
    causes, where = defaultdict(lambda: [0, 0.0]), defaultdict(float)
    for t in closed:
        c = causes[cause_of(t)]
        c[0] += 1
        c[1] += t.pnl_rs or 0
        for s in json.loads(getattr(t, "situation", None) or "[]"):
            where[s] += t.pnl_rs or 0
    lost = {k: v for k, v in causes.items() if k != "win"}
    net = sum(t.pnl_rs or 0 for t in closed)
    main = min(lost, key=lambda k: lost[k][1]) if lost and net < 0 else "price"
    bad = min(where, key=where.get) if where and min(where.values()) < 0 else None
    before = acc.equity
    amount, pct = virtual.topup(before, acc.start_capital, need)
    acc.equity = round(before + amount, 2)
    if hasattr(acc, "peak_equity"):
        acc.peak_equity = round(acc.peak_equity + amount, 2)      # added money neither hides nor makes a fall
    db.add(Refill(kind=kind, account_key=key, ts=virtual._utc(now), before=round(before, 2), amount=amount,
                  payload=json.dumps({"need": round(need, 2), "pct": pct, "trades": len(closed), "wins": causes["win"][0] if "win" in causes else 0,
                                      "net": round(net, 2), "main": main, "bad_situation": bad,
                                      "causes": {k: [v[0], round(v[1], 2)] for k, v in causes.items()}}, ensure_ascii=False)))
    logger.info(f"Refill: {kind} {key} +{amount:.0f} ({main})")


def refill_plan_account(db, acc, need, now):
    from models import VirtualTrade
    _refill(db, "plan", acc.key, acc, need, now, db.query(VirtualTrade).filter(VirtualTrade.account_key == acc.key).all())


# ─── Live steps ─────────────────────────────────────────────────────
def _close(acc, t, spot, vix, now, why):
    R = virtual.RULES
    prem = max(0.05, virtual.premium_now(t, spot, vix, now) - R["slippage_pts"])
    cost = virtual._charges(t.entry_premium, prem, t.qty)
    t.exit_index, t.exit_premium, t.exit_ts, t.exit_reason = round(spot, 2), round(prem, 2), virtual._utc(now), why
    t.pnl_rs = round((prem - t.entry_premium) * t.qty - cost, 2)
    t.status = "CLOSED"
    t.cause = cause_of(t)
    acc.equity = round(acc.equity + t.pnl_rs, 2)


def _symbol(row):
    return next((s[4:] for s in json.loads(row.situation) if s.startswith("sym_")), None)


def _fill_later(db, cut, symbol, spot, scale=1.0):
    for row in db.query(IndicatorCheck).filter(IndicatorCheck.after30.is_(None), IndicatorCheck.ts <= cut,
                                               IndicatorCheck.ts >= cut - dt.timedelta(minutes=9)).all():
        if _symbol(row) == symbol:
            row.after30 = round((spot - row.spot) * scale, 2)


def _data_time(symbol, last_candle_seconds, now):
    """The moment the index's newest price belongs to. Yahoo sends BSE prices 15 minutes late (NSE ones
    at once), so a Sensex check is recorded at the time of its own price, never at the time it arrived."""
    late = now.hour * 3600 + now.minute * 60 + now.second - last_candle_seconds
    if symbol not in LATE_FEEDS or not 120 < late <= LATE_FEEDS[symbol]:
        return now
    return now.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(seconds=last_candle_seconds + 60)


def on_other(factory, symbol, signal, spot, candles, ctx, vix, nifty_spot, now=None):
    """The same record on another index (no trades). Moves are stored in NIFTY-sized points."""
    import breakout
    now = _data_time(symbol, candles[-1][0], now or config.get_ist_now())
    sec = now.hour * 3600 + now.minute * 60 + now.second
    if not factory or not virtual._trading_day(now.date()) or not 33300 <= sec <= 55800 or not virtual._fresh(candles[-1][0], now):
        return
    v = votes(signal, spot, breakout.signal(candles, spot, ctx, sec), ctx)
    with _lock:
        db = factory()
        try:
            near = db.query(IndicatorCheck).filter(IndicatorCheck.ts > virtual._utc(now - dt.timedelta(seconds=60))).all()
            if any(_symbol(r) == symbol for r in near):
                return                             # no newer price since the last check (a late feed after the close)
            _fill_later(db, virtual._utc(now - dt.timedelta(seconds=AHEAD_S)), symbol, spot, nifty_spot / spot)
            db.add(IndicatorCheck(ts=virtual._utc(now), spot=round(spot, 2), votes=json.dumps(v), rebuilt=False,
                                  situation=json.dumps(situation(candles, ctx, vix, now.date()) + ["sym_" + symbol])))
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Scoreboard: {symbol} error: {e}")
        finally:
            db.close()


def on_check(factory, signal, trade_signal, spot, candles, ctx, vix, now=None, bnf=0):
    """Every engine check in market hours: record votes, fill 30-minute results, trade the indicator accounts."""
    now = now or config.get_ist_now()
    sec = now.hour * 3600 + now.minute * 60 + now.second
    if not factory or not virtual.ENABLED or not virtual._trading_day(now.date()) or not 33300 <= sec <= 55800 \
            or not virtual._fresh(candles[-1][0], now):
        return
    v, tags = votes(signal, spot, trade_signal, ctx, bnf), situation(candles, ctx, vix, now.date())
    with _lock:
        db = factory()
        try:
            cut = virtual._utc(now - dt.timedelta(seconds=AHEAD_S))
            _fill_later(db, cut, None, spot)
            db.add(IndicatorCheck(ts=virtual._utc(now), spot=round(spot, 2), votes=json.dumps(v), situation=json.dumps(tags), rebuilt=False))
            flt = filters.current(db, now)
            expiry = virtual.contract_expiry(now)
            can_enter = dt.time(9, 45) <= now.time() <= virtual.ENTRY_UNTIL and ctx
            accs = {a.key: a for a in db.query(IndicatorAccount).all()}
            opens = {t.account_key: t for t in db.query(IndicatorTrade).filter(IndicatorTrade.status == "OPEN").all()}
            for k in INDICATORS:
                acc = accs.get(k)
                if acc is None:
                    acc = IndicatorAccount(key=k, start_capital=START, equity=START, last_vote=0)
                    db.add(acc)
                x, before = v[k], acc.last_vote or 0
                acc.last_vote = x
                t = opens.get(k)
                side = 1 if x > 0 else -1
                if t and x and (t.direction == "LONG") != (x > 0):
                    _close(acc, t, spot, vix, now, "flip")
                    t = None
                if t or not x or x == before or not can_enter:
                    continue                       # only a fresh signal opens a trade
                if flt["active"] and filters.stopped_by(flt["table"], k, tags):
                    acc.last_vote = 0              # paused here; may still enter once the situation changes
                    continue
                opt, strike = ("CE" if x > 0 else "PE"), int(round(spot / 50) * 50)
                iv = float(vix) if vix and vix > 0 else virtual.RULES["default_iv"]
                prem = round(virtual.bs_price(spot, strike, virtual._years_to(expiry, now), iv, opt) + virtual.RULES["slippage_pts"], 2)
                need = prem * NIFTY_LOT_SIZE * 1.001 + virtual.RULES["cash_buffer_rs"]
                if acc.equity < need:
                    _refill(db, "indicator", k, acc, need, now, db.query(IndicatorTrade).filter(IndicatorTrade.account_key == k).all())
                stop = round(STOP_ADR * ctx["adr"], 2)
                db.add(IndicatorTrade(account_key=k, direction="LONG" if x > 0 else "SHORT", opt_type=opt, strike=strike, expiry=expiry,
                                      qty=NIFTY_LOT_SIZE, iv=iv, risk_pts=stop, entry_index=round(spot, 2), entry_premium=prem,
                                      stop_index=round(spot - side * stop, 2), best_index=round(spot, 2), entry_ts=virtual._utc(now),
                                      situation=json.dumps(tags), votes=json.dumps(v), status="OPEN"))
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Scoreboard: check error: {e}")
        finally:
            db.close()


def on_price(factory, spot, vix, now=None):
    """Every price poll: stop-losses and the end of the day for the indicator accounts."""
    if not factory or not spot or not virtual.ENABLED:
        return
    now = now or config.get_ist_now()
    with _lock:
        db = factory()
        try:
            opens = db.query(IndicatorTrade).filter(IndicatorTrade.status == "OPEN").all()
            if not opens:
                return
            accs = {a.key: a for a in db.query(IndicatorAccount).all()}
            for t in opens:
                acc, long = accs[t.account_key], t.direction == "LONG"
                t.best_index = max(t.best_index, spot) if long else min(t.best_index, spot)
                out = virtual.EXPIRY_EXIT if t.expiry == now.date() else virtual.SQUARE_OFF
                if virtual._ist_day(t.entry_ts) != now.date():
                    _close(acc, t, spot, vix, now, "stale")
                elif now.time() >= out:
                    _close(acc, t, spot, vix, now, "time")
                elif spot <= t.stop_index if long else spot >= t.stop_index:
                    _close(acc, t, spot, vix, now, "sl")
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Scoreboard: price error: {e}")
        finally:
            db.close()


# ─── Filling the checks from the last month (once) ──────────────────
def backfill(factory):
    """Records of the past month from 1-minute candles, for NIFTY, BankNifty and Sensex. Rows built
    earlier only get the votes of indicators added since. Returns the number of rows written."""
    import breakout
    import replay
    db, n = factory(), 0
    try:
        old = {}
        for row in db.query(IndicatorCheck).filter(IndicatorCheck.rebuilt.is_(True)).all():
            old[(_symbol(row), virtual._aware(row.ts))] = row
        first = next((r for (sym, _), r in old.items() if sym is None), None)
        done = {None: bool(first and "bnf" in json.loads(first.votes)), **{o: any(sym == o for sym, _ in old) for o in OTHERS}}
        if all(done.values()):
            return 0
        bnf_days = {d: c for d, c, _ in replay.fetch_month(symbol="banknifty")} if not done[None] else {}
        for sym in [None, *OTHERS]:
            if done[sym]:
                continue
            ctxs = breakout.contexts(period="1y", symbol=sym or "nifty")
            for day, candles, vix in replay.fetch_month(symbol=sym or "nifty"):
                ctx, at = ctxs.get(day), {c[0]: c for c in candles}
                scale = 1.0 if sym is None else 25500 / candles[0][4]       # NIFTY-sized points
                for i, sig, spot in replay.engine_checks(candles):
                    cs, sec = candles[:i], candles[i][0]
                    later = at.get(sec + AHEAD_S - 60)
                    bnf = bnf_vote([c for c in bnf_days.get(day, []) if c[0] < sec]) if sym is None else 0
                    v = json.dumps(votes(sig, spot, breakout.signal(cs, spot, ctx, sec), ctx, bnf))
                    ts = virtual._utc(replay._at(day, sec))
                    if (sym, ts) in old:
                        old[(sym, ts)].votes = v
                    else:
                        db.add(IndicatorCheck(ts=ts, spot=round(spot, 2), votes=v, rebuilt=True,
                                              situation=json.dumps(situation(cs, ctx, vix, day) + (["sym_" + sym] if sym else [])),
                                              after30=round((later[4] - spot) * scale, 2) if later else None))
                    n += 1
            db.commit()
        filters.reset()
        logger.info(f"Scoreboard: {n} past checks written")
        return n
    except Exception as e:
        db.rollback()
        logger.error(f"Scoreboard: rebuild error: {e}")
        return n
    finally:
        db.close()


def fill_gaps(factory, now=None):
    """Past sessions with too few checks on BankNifty or Sensex, completed from 1-minute candles and
    marked rebuilt. Rows already there are left as they are. Returns the number of rows written."""
    import breakout
    import replay
    now, n = now or config.get_ist_now(), 0
    db = factory()
    try:
        have = {s: {} for s in OTHERS}
        for r in db.query(IndicatorCheck).filter(IndicatorCheck.ts >= virtual._utc(now - dt.timedelta(days=30))).all():
            if _symbol(r) in have:
                t = virtual._aware(r.ts).astimezone(virtual.IST)
                have[_symbol(r)].setdefault(t.date(), []).append(t.hour * 3600 + t.minute * 60 + t.second)
        last = now.date() if now.time() >= dt.time(15, 50) else now.date() - dt.timedelta(days=1)
        for sym in OTHERS:
            thin = {d for d in (last - dt.timedelta(days=i) for i in range(28)) if config.is_trading_day(d) and len(have[sym].get(d, [])) < FULL_DAY}
            if not thin:
                continue
            ctxs = breakout.contexts(period="1y", symbol=sym, now=now + dt.timedelta(days=1))
            for day, candles, vix in replay.fetch_month(now=now, symbol=sym):
                if day not in thin:
                    continue
                ctx, at, known = ctxs.get(day), {c[0]: c for c in candles}, have[sym].get(day, [])
                scale = 25500 / candles[0][4]                       # NIFTY-sized points
                for i, sig, spot in replay.engine_checks(candles):
                    cs, sec = candles[:i], candles[i][0]
                    if any(abs(sec - k) <= 100 for k in known):
                        continue
                    later = at.get(sec + AHEAD_S - 60)
                    db.add(IndicatorCheck(ts=virtual._utc(replay._at(day, sec)), spot=round(spot, 2), rebuilt=True,
                                          votes=json.dumps(votes(sig, spot, breakout.signal(cs, spot, ctx, sec), ctx)),
                                          situation=json.dumps(situation(cs, ctx, vix, day) + ["sym_" + sym]),
                                          after30=round((later[4] - spot) * scale, 2) if later else None))
                    n += 1
            db.commit()
        if n:
            filters.reset()
        logger.info(f"Scoreboard: {n} missing checks filled")
        return n
    except Exception as e:
        db.rollback()
        logger.error(f"Scoreboard: gap error: {e}")
        return n
    finally:
        db.close()


def maybe_fill_gaps(factory):
    """Called every indicator cycle: once a session after 16:10 IST, in its own thread."""
    global _gap_day
    now = config.get_ist_now()
    if not factory or _gap_day == now.date() or not config.is_trading_day(now.date()) or now.time() < dt.time(16, 10):
        return
    _gap_day = now.date()
    threading.Thread(target=fill_gaps, args=(factory,), daemon=True, name="scoreboard_gaps").start()


def start_backfill(factory, delay=90):
    def work():
        time.sleep(delay)
        now = config.get_ist_now()
        if now.weekday() < 5 and dt.time(9, 0) <= now.time() < dt.time(15, 35):
            return                                  # the live engine needs the CPU
        backfill(factory)
    threading.Thread(target=work, daemon=True, name="scoreboard_backfill").start()


# ─── For the page ───────────────────────────────────────────────────
def _cell(pairs):
    rows, seen = [x for x, _ in pairs], len({d for _, d in pairs})
    n = len(rows)
    if not n:
        return {"n": 0, "mark": "few"}
    avg = sum(rows) / n
    return {"n": n, "sessions": seen, "right": round(sum(x > 0 for x in rows) / n * 100), "pts": round(avg, 1),
            "mark": "few" if n < MIN_N or seen < MIN_SESSIONS else "good" if avg >= NEED_PTS else "weak" if avg > 0 else "bad"}


def _name(d, k):
    return {"hi": d[k][0], "en": d[k][1]} if k in d else None


def read(db):
    if _cache["data"] and time.time() - _cache["at"] < 90:
        return _cache["data"]
    gains, live, others = defaultdict(lambda: defaultdict(list)), 0, 0
    checks = db.query(IndicatorCheck.votes, IndicatorCheck.situation, IndicatorCheck.after30, IndicatorCheck.rebuilt, IndicatorCheck.ts).all()
    for vs, ss, a, rebuilt, ts in checks:
        live += not rebuilt
        tags = json.loads(ss)
        sym = next((s for s in tags if s.startswith("sym_")), None)
        others += bool(sym)
        if a is None:
            continue
        for k, x in json.loads(vs).items():
            if x:
                for s in [sym] if sym else ["all"] + tags:      # the main figures are NIFTY only
                    gains[k][s].append((a * x, ts.date()))
    trades = db.query(IndicatorTrade).order_by(IndicatorTrade.id.desc()).all()
    accs = {a.key: a for a in db.query(IndicatorAccount).all()}
    refills = db.query(Refill).order_by(Refill.id.desc()).all()
    out = []
    for k in INDICATORS:
        mine = [t for t in trades if t.account_key == k]
        closed = [t for t in mine if t.status == "CLOSED"]
        causes = defaultdict(int)
        for t in closed:
            causes[t.cause] += 1
        rf = [r for r in refills if r.kind == "indicator" and r.account_key == k]
        out.append({"key": k, "name": _name(INDICATORS, k), "all": _cell(gains[k]["all"]),
                    "situations": [dict(_cell(gains[k][s]), key=s, name=_name(SITUATIONS, s)) for s in SITUATIONS]
                    + [dict(_cell(gains[k]["sym_" + s]), key=s, name=_name(OTHERS, s)) for s in OTHERS if k != "bnf"],
                    "account": {"equity": round(accs[k].equity, 2) if k in accs else START, "trades": len(closed),
                                "wins": sum((t.pnl_rs or 0) > 0 for t in closed), "pnl": round(sum(t.pnl_rs or 0 for t in closed), 2),
                                "open": any(t.status == "OPEN" for t in mine), "refills": len(rf), "refilled_rs": round(sum(r.amount for r in rf), 2),
                                "causes": [{"name": _name(CAUSES, c), "n": n} for c, n in causes.items()]}})
    reg = []
    for r in refills[:80]:
        p = json.loads(r.payload)
        reg.append({"time": virtual._fmt_ts(r.ts), "pct": p.get("pct"),
                    "account": _name(INDICATORS, r.account_key) if r.kind == "indicator" else
                    {"hi": f"₹{virtual.PROFILE[r.account_key]['start']:,} वाला खाता", "en": f"₹{virtual.PROFILE[r.account_key]['start']:,} account"},
                    "before": r.before, "amount": r.amount, "trades": p["trades"], "wins": p["wins"], "net": p["net"],
                    "main": _name(CAUSES, p["main"]), "bad_situation": _name(SITUATIONS, p.get("bad_situation")),
                    "causes": [{"name": _name(CAUSES, c), "n": v[0], "rs": v[1]} for c, v in p["causes"].items()]})
    recent = [{"time": virtual._fmt_ts(t.entry_ts), "indicator": _name(INDICATORS, t.account_key), "direction": t.direction,
               "name": f"NIFTY {t.strike} {t.opt_type}", "pnl_rs": t.pnl_rs, "status": t.status, "cause": _name(CAUSES, t.cause),
               "exit": _name(EXITS, t.exit_reason), "situation": [_name(SITUATIONS, s) for s in json.loads(t.situation or "[]")]} for t in trades[:40]]
    data = {"checks": len(checks) - others, "other_checks": others, "live_checks": live, "ahead_min": AHEAD_S // 60, "need_pts": NEED_PTS, "min_n": MIN_N,
            "indicators": out, "refills": reg, "recent": recent, "filters": filters.page(db)}
    _cache.update(at=time.time(), data=data)
    return data
