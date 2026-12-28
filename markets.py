"""
GOAT PRO — कई बाज़ार, एक ही नियम (the same rule on 58 markets)

Asked for by the owner on 28 Dec 2026: one market gives about one trade in three days, far too few to
judge a rule. So the accounts' rule (breakout.py: first-hour break in the direction of the daily trend,
stop at a quarter of the average daily range, out at the end of the session) is followed on 4 indices, all
50 shares of the NIFTY 50 (the list in force since 30 Sep 2026) and 4 commodities.

    prices    only real ones, hourly bars from Yahoo. No option price is estimated: a trade is ₹1 lakh
              of the thing itself, up or down, and its result is the move in %, less an estimated cost.
    session   India 9:15–15:30, out at 15:15. Commodities 9:30–22:30 (Yahoo's bars start at :30), out at
              22:30. Their prices are the US futures in dollars, not MCX's in rupees.
    history   the past ~2.9 years, once, as a test on markets the rule was NOT chosen on (NIFTY is the one
              it was chosen on, so it is left out of the main figure). Today's list of shares is used for the
              past too, which flatters it a little: companies that fell out of the index are missing.
    live      sessions from START on. The rule was fixed before them. The owner's target is the week from
              the expiry of 29 December to the expiry of 5 January; counting goes on after it.

A session's trade follows from its bars alone, so nothing is lost when the server sleeps: it is worked
out at the next start. The rule, sessions and costs were fixed before the first result was seen.
Markets move together, so ten trades on one day are not ten proofs: `t` is taken over days.
Apart from the five accounts, the indicator accounts and the frozen rule.
"""

import datetime as dt
import logging
import math
import threading
import time
from collections import defaultdict

import yfinance as yf

import breakout
import config
from config import IST
from models import MarketTrade

logger = logging.getLogger(__name__)
HOUR = 3600
START = dt.date(2026, 12, 29)
STAKE = 100000                                       # ₹ of the market per trade
WEEK_END = dt.date(2027, 1, 5)
NEED_T = 2.0
GROUPS = {   # open, hours until the exit, cost of a round trip in % (taxes, fees, slippage: an estimate)
    "index": {"open": 9 * HOUR + 900, "exit": 6, "cost": 0.07, "name": ("इंडेक्स", "Indices")},
    "stock": {"open": 9 * HOUR + 900, "exit": 6, "cost": 0.09, "name": ("शेयर", "Shares")},
    "commodity": {"open": 9 * HOUR + 1800, "exit": 13, "cost": 0.06, "name": ("कमोडिटी", "Commodities")},
}
NIFTY50 = {   # NSE symbol: name
    "ADANIENT": "Adani Enterprises", "ADANIPORTS": "Adani Ports", "APOLLOHOSP": "Apollo Hospitals", "ASIANPAINT": "Asian Paints",
    "AXISBANK": "Axis Bank", "BAJAJ-AUTO": "Bajaj Auto", "BAJFINANCE": "Bajaj Finance", "BAJAJFINSV": "Bajaj Finserv",
    "BEL": "Bharat Electronics", "BHARTIARTL": "Bharti Airtel", "BSE": "BSE", "CIPLA": "Cipla",
    "COALINDIA": "Coal India", "DRREDDY": "Dr Reddy's", "EICHERMOT": "Eicher Motors", "ETERNAL": "Eternal",
    "GRASIM": "Grasim", "HCLTECH": "HCLTech", "HDFCBANK": "HDFC Bank", "HDFCLIFE": "HDFC Life",
    "HINDALCO": "Hindalco", "HINDUNILVR": "Hindustan Unilever", "ICICIBANK": "ICICI Bank", "INDIGO": "IndiGo",
    "INFY": "Infosys", "ITC": "ITC", "JIOFIN": "Jio Financial", "JSWSTEEL": "JSW Steel",
    "KOTAKBANK": "Kotak Bank", "LT": "L&T", "M&M": "Mahindra & Mahindra", "MARUTI": "Maruti Suzuki",
    "MAXHEALTH": "Max Healthcare", "NESTLEIND": "Nestle India", "NTPC": "NTPC", "ONGC": "ONGC",
    "POWERGRID": "Power Grid", "RELIANCE": "Reliance", "SBILIFE": "SBI Life", "SBIN": "SBI",
    "SHRIRAMFIN": "Shriram Finance", "SUNPHARMA": "Sun Pharma", "TCS": "TCS", "TATACONSUM": "Tata Consumer",
    "TMPV": "Tata Motors PV", "TATASTEEL": "Tata Steel", "TECHM": "Tech Mahindra", "TITAN": "Titan",
    "TRENT": "Trent", "ULTRACEMCO": "UltraTech Cement",
}
MARKETS = {  # key: (Yahoo symbol, group, Hindi, English, minutes Yahoo is late)
    "nifty": ("^NSEI", "index", "NIFTY", "NIFTY", 2),
    "banknifty": ("^NSEBANK", "index", "BankNifty", "BankNifty", 2),
    "finnifty": ("NIFTY_FIN_SERVICE.NS", "index", "FinNifty", "FinNifty", 2),
    "sensex": ("^BSESN", "index", "Sensex", "Sensex", 20),
    "crude": ("CL=F", "commodity", "क्रूड ऑयल", "Crude oil", 20),
    "natgas": ("NG=F", "commodity", "नैचुरल गैस", "Natural gas", 20),
    "gold": ("GC=F", "commodity", "सोना", "Gold", 20),
    "silver": ("SI=F", "commodity", "चाँदी", "Silver", 20),
}
MARKETS.update({k.lower(): (k + ".NS", "stock", v, v, 2) for k, v in NIFTY50.items()})
_lock = threading.Lock()
_state = {"now": {}, "at": None, "history": None, "error": None, "started": False, "final": {}}


# ─── Data ───────────────────────────────────────────────────────────
def to_sessions(rows, group):
    """rows: [(IST datetime, o, h, l, c)] -> {date: {hour number since the open: [o, h, l, c]}}."""
    G, out = GROUPS[group], defaultdict(dict)
    for t, o, h, l, c in rows:
        if t.weekday() >= 5 or not all(x == x and x > 0 for x in (o, h, l, c)):
            continue
        n = (t.hour * HOUR + t.minute * 60 - G["open"]) // HOUR
        last = G["exit"] if group != "commodity" else G["exit"] - 1        # India also has the bar of 15:15
        if not 0 <= n <= last or t.hour * 60 + t.minute >= 930 and group != "commodity":
            continue
        b = out[t.date()].get(n)
        out[t.date()][n] = [o, h, l, c] if b is None else [b[0], max(b[1], h), min(b[2], l), c]
    return dict(out)


def fetch(key, period):
    symbol, group = MARKETS[key][:2]
    hist = yf.Ticker(symbol).history(period=period, interval="60m", auto_adjust=False)
    return to_sessions([(i.tz_convert(IST), float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"])) for i, r in hist.iterrows()], group)


def contexts(sessions, today):
    """What was known before each day opened, from the full sessions before it."""
    rows = [(d, max(b[1] for b in s.values()), min(b[2] for b in s.values()), s[max(s)][3])
            for d, s in sorted(sessions.items()) if d < today and len(s) >= 6]
    return breakout.build_contexts(rows, today)


# ─── The rule on one session ────────────────────────────────────────
def session(bars, ctx, group, done):
    """bars: {n: [o, h, l, c]}; done: hours of the session that are complete. Returns {"state", ...}:
    forming · waiting · none (no break) · against (the trend) · nodata · open · closed."""
    G = GROUPS[group]
    if not ctx or not bars:
        return {"state": "nodata"}
    if done < 1:
        return {"state": "forming"}
    if any(n not in bars for n in range(min(done, 5))):
        return {"state": "nodata"}                      # a missing hour could hide the first break
    hi, lo = bars[0][1], bars[0][2]
    for n in range(1, 5):                               # closes at open + 2, 3, 4 and 5 hours
        if n >= done:
            return {"state": "waiting"}
        c = bars[n][3]
        side = 1 if c > hi else -1 if c < lo else 0
        if side:
            break
    else:
        return {"state": "none"}
    if (side > 0) != (ctx["pc"] > ctx["ema20"]):
        return {"state": "against", "side": side}
    stop = c - side * breakout.STOP_ADR * ctx["adr"]
    r = {"state": "open", "side": side, "hour": n + 1, "entry": c, "stop": stop, "risk_pct": breakout.STOP_ADR * ctx["adr"] / c * 100}
    price = c
    for m in range(n + 1, G["exit"]):
        b = bars.get(m)
        if b:
            hit = b[0] if (b[0] - stop) * side <= 0 else stop if (((b[2] if side > 0 else b[1]) - stop) * side <= 0) else None
            if hit is not None:
                r.update(state="closed", exit=hit, why="stop")
                break
            price = b[3]
    else:
        if done >= G["exit"]:
            r.update(state="closed", exit=price, why="end")
    r["gross_pct"] = (r.get("exit", price) - c) * side / c * 100
    r["net_pct"] = r["gross_pct"] - G["cost"]
    return r


def hours_done(day, key, now):
    """How many hours of that day's session are complete, allowing for Yahoo's delay."""
    group, late = MARKETS[key][1], MARKETS[key][4]
    if day < now.date():
        return 99
    s = now.hour * HOUR + now.minute * 60 - late * 60 - GROUPS[group]["open"]
    return max(0, s // HOUR)


# ─── Recording ──────────────────────────────────────────────────────
def _row(key, day, r):
    return MarketTrade(market=key, day=day, live=day >= START, side=r["side"], hour=r["hour"], entry=r["entry"], stop=r["stop"], exit=r["exit"],
                       why=r["why"], risk_pct=round(r["risk_pct"], 4), gross_pct=round(r["gross_pct"], 4), net_pct=round(r["net_pct"], 4))


def build_history(factory, now=None):
    """Every past session before START, once per market."""
    now, n = now or config.get_ist_now(), 0
    for key, m in MARKETS.items():
        db = factory()
        try:
            if db.query(MarketTrade).filter(MarketTrade.market == key, MarketTrade.live.is_(False)).first():
                continue
            ss = fetch(key, "729d")
            ctxs = contexts(ss, now.date())
            for d, bars in sorted(ss.items()):
                if d >= min(START, now.date()):
                    continue
                r = session(bars, ctxs.get(d), m[1], 99)
                if r["state"] == "closed":
                    db.add(_row(key, d, r))
                    n += 1
            db.commit()
        except Exception as e:
            db.rollback()
            _state["error"] = f"{key}: {type(e).__name__}"
            logger.error(f"Markets: history of {key}: {e}")
        finally:
            db.close()
    _state["history"] = None
    logger.info(f"Markets: {n} past trades written")
    return n


def refresh(factory, now=None):
    """Today's state of every market, and every finished session since START that is not stored yet."""
    now = now or config.get_ist_now()
    today = now.date()
    if _state["final"].get("day") != today:
        _state["final"] = {"day": today}
    final, seen = _state["final"], {}
    for key, m in MARKETS.items():
        if key in final:                                # decided for today: nothing more to fetch
            seen[key] = final[key]
            continue
        db = factory()
        try:
            ss = fetch(key, "3mo")
            ctxs = contexts(ss, today)
            have = {d for (d,) in db.query(MarketTrade.day).filter(MarketTrade.market == key, MarketTrade.live.is_(True)).all()}
            for d in [d for d in ss if START <= d <= today and d not in have]:
                r = session(ss[d], ctxs.get(d), m[1], hours_done(d, key, now))
                if r["state"] == "closed":
                    db.add(_row(key, d, r))
            db.commit()
            if today in ss:
                seen[key] = session(ss[today], ctxs.get(today), m[1], hours_done(today, key, now))
                if seen[key]["state"] in ("closed", "against", "none"):
                    final[key] = seen[key]
        except Exception as e:
            db.rollback()
            _state["error"] = f"{key}: {type(e).__name__}"
            logger.error(f"Markets: {key}: {e}")
        finally:
            db.close()
    with _lock:
        _state.update(now=seen, at=now)
    return seen


# ─── Figures ────────────────────────────────────────────────────────
def stats(rows):
    """rows: [(day, gross %, net %)]. t over days, because markets move together."""
    n = len(rows)
    if not n:
        return {"n": 0}
    days = defaultdict(list)
    for d, _, net in rows:
        days[d].append(net)
    x = [sum(v) / len(v) for v in days.values()]
    m = sum(x) / len(x)
    sd = math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1)) if len(x) > 1 else 0
    return {"n": n, "days": len(x), "win": round(sum(r[2] > 0 for r in rows) / n * 100), "gross": round(sum(r[1] for r in rows) / n, 4),
            "net": round(sum(r[2] for r in rows) / n, 4), "rs": round(sum(r[2] for r in rows) / n * STAKE / 100), "total_rs": round(sum(r[2] for r in rows) * STAKE / 100),
            "t": round(m / (sd / math.sqrt(len(x))), 2) if sd else 0.0}


def _figures(rows):
    f = lambda rs: stats([(r.day, r.gross_pct, r.net_pct) for r in rs])
    return {"all": f(rows), "others": f([r for r in rows if r.market != "nifty"]),
            "groups": {g: f([r for r in rows if MARKETS[r.market][1] == g]) for g in GROUPS},
            "markets": {k: f([r for r in rows if r.market == k]) for k in MARKETS}}


def read(db):
    if _state["history"] is None:
        old = [r for r in db.query(MarketTrade).filter(MarketTrade.live.is_(False)).all() if r.market in MARKETS]
        h = _figures(old)
        h.update({"from": min(r.day for r in old).isoformat(), "to": max(r.day for r in old).isoformat()} if old else {})
        _state["history"] = h if old and len({r.market for r in old}) >= 0.9 * len(MARKETS) else None
    else:
        h = _state["history"]
    live = [r for r in db.query(MarketTrade).filter(MarketTrade.live.is_(True)).order_by(MarketTrade.day.desc(), MarketTrade.id.desc()).all() if r.market in MARKETS]
    lv = _figures(live)
    a = lv["all"]
    with _lock:
        now, at = dict(_state["now"]), _state["at"]
    keep = ("state", "side", "why")
    f = lambda rs: stats([(r.day, r.gross_pct, r.net_pct) for r in rs])
    days = sorted({r.day for r in live}, reverse=True)
    week = f([r for r in live if r.day <= WEEK_END])
    passed = bool(h["others"]["n"] and h["others"]["t"] >= NEED_T and a["n"] and a["net"] > 0)
    return {"start": START.isoformat(), "stake": STAKE, "need": {"t": NEED_T}, "proven": passed,
            "week": dict(week, to=WEEK_END.isoformat(), over=config.get_ist_now().date() > WEEK_END),
            "days": [dict(f([r for r in live if r.day == d]), day=d.isoformat()) for d in days[:10]],
            "names": {k: {"hi": m[2], "en": m[3], "group": m[1]} for k, m in MARKETS.items()},
            "groups": {g: {"hi": v["name"][0], "en": v["name"][1], "cost_pct": v["cost"]} for g, v in GROUPS.items()},
            "at": at.isoformat(timespec="seconds") if at else None, "error": _state["error"],
            "today": {k: {x: r[x] for x in keep if x in r} | ({"rs": round(r["net_pct"] * STAKE / 100)} if "net_pct" in r else {}) for k, r in now.items()},
            "live": lv, "history": h,
            "recent": [{"market": r.market, "day": r.day.isoformat(), "side": r.side, "why": r.why, "rs": round(r.net_pct * STAKE / 100)} for r in live[:30]]}


# ─── Thread ─────────────────────────────────────────────────────────
def _quiet(now):
    """The live engine needs the small server's CPU in Indian market hours."""
    return not (config.is_trading_day(now.date()) and dt.time(9, 0) <= now.time() < dt.time(15, 35))


def _loop(factory):
    """Every half hour, at :20 and :50, when the last hour's bars are complete; the past once, in quiet hours."""
    time.sleep(100)
    slot, tries = None, 0
    while True:
        try:
            now = config.get_ist_now()
            this = (now.date(), now.hour, now.minute >= 50) if now.minute >= 20 else (now.date(), now.hour - 1, True)
            if slot is None or this != slot and now.weekday() < 5 and now.hour >= 9:
                refresh(factory, now)
                slot = this
            if tries < 3 and _quiet(now):
                tries += 1
                build_history(factory, now)
        except Exception as e:
            logger.error(f"Markets: loop: {e}")
        time.sleep(60)


def start(factory):
    if not _state["started"]:
        _state["started"] = True
        threading.Thread(target=_loop, args=(factory,), daemon=True, name="markets").start()
