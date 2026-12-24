"""
GOAT PRO — छुट्टी के पार ख़ास सौदा (special trades carried over a long holiday)

Asked for by the owner on 24 Dec 2026: the market is shut 25–27 Dec, opens on Monday the 28th and the
weekly contract expires on Tuesday the 29th. Can the indicators catch Monday's move?

Everything is fixed BEFORE the holiday, from the last recorded check of the last session, and never changed:
    calls    each indicator's vote at that moment, their majority, the accounts' rule, and "both sides"
             (one CE and one PE: right if the move is bigger than what was paid)
    trade    1 lot of the at-the-money option of the coming expiry for each call; virtual money
    range    how far Monday may go: from India VIX, and from every past holiday of 3 days or more
Marked at Monday's first price (the gap), closed at 15:25 on Monday. The expiry-day price is noted
too, as "what if it had been kept". No stop: none works while the market is shut; the most a trade
can lose is what was paid. Only one event at a time, so this is one observation, never proof.

Kept apart from the five accounts, the indicator accounts and the frozen rule: one row of its own in
special_events, no other table is touched.
"""

import datetime as dt
import json
import logging
import math
import time

import config
import moves
import scoreboard
import virtual
from config import NIFTY_LOT_SIZE as LOT
from models import IndicatorCheck, SpecialEvent

logger = logging.getLogger(__name__)
D = dt.date
EVENTS = [{"key": "2026-12-28", "from": D(2026, 12, 24), "day": D(2026, 12, 28), "expiry": D(2026, 12, 29)}]
NAMES = dict({"both": ("दोनों ओर (CE + PE)", "Both sides (CE + PE)"), "team": ("सब इंडिकेटर का बहुमत", "Majority of all indicators"),
              "rule": ("पाँचों खातों का नियम", "Rule of the five accounts")}, **scoreboard.INDICATORS)
LOCK_AT, OPEN_AT, CLOSE_AT, EXPIRY_AT = dt.time(15, 31), dt.time(9, 16), dt.time(15, 25), dt.time(15, 0)
OLDEST = dt.time(14, 30)         # the last check of the session must be later than this
_state = {"next": 0.0}


def _checks(db, day):
    """NIFTY checks of one day, oldest first: [(time, spot, votes, tags)]."""
    a = virtual.IST.localize(dt.datetime.combine(day, dt.time(0)))
    rows = db.query(IndicatorCheck).filter(IndicatorCheck.ts >= virtual._utc(a), IndicatorCheck.ts < virtual._utc(a + dt.timedelta(days=1))) \
        .order_by(IndicatorCheck.ts).all()
    out = [(virtual._aware(r.ts).astimezone(virtual.IST), r.spot, json.loads(r.votes), json.loads(r.situation)) for r in rows]
    return [r for r in out if not any(s.startswith("sym_") for s in r[3])]


def _price(spot, strike, vix, at, expiry):
    t = virtual._years_to(expiry, at)
    return {o: round(max(0.05, virtual.bs_price(spot, strike, t, vix, o)), 2) for o in ("CE", "PE")}


def past_holidays(rows, min_days=4):
    """rows: [(date, open, high, low, close)]. What NIFTY did on the first day after the market was shut
    for 3 days or more (min_days calendar days between two sessions), in % of the last close."""
    x = [((d - p[0]).days, (o / p[4] - 1) * 100, (c / p[4] - 1) * 100, (h - l) / p[4] * 100) for p, (d, o, h, l, c) in zip(rows, rows[1:])]

    def stats(sel):
        if len(sel) < 8:
            return None
        q = lambda v, f: round(sorted(v)[min(int(f * len(v)), len(v) - 1)], 2)
        gap, move = [abs(s[1]) for s in sel], [abs(s[2]) for s in sel]
        return {"n": len(sel), "gap": q(gap, .5), "gap80": q(gap, .8), "move": q(move, .5), "move80": q(move, .8),
                "range": q([s[3] for s in sel], .5), "up": round(sum(s[2] > 0 for s in sel) / len(sel) * 100)}
    return {"after": stats([s for s in x if s[0] >= min_days]), "other": stats([s for s in x if s[0] < min_days])}


def _history(day):
    import yfinance as yf
    h = yf.Ticker(config.SYMBOLS["nifty"]).history(period="10y", interval="1d")
    rows = [(i.date(), *(float(r[c]) for c in ("Open", "High", "Low", "Close"))) for i, r in h.iterrows()]
    return past_holidays([r for r in rows if r[0] < day and all(v == v and v > 0 for v in r[1:])])


def lock(db, ev, vix, now, history=_history):
    """Fix the calls, the prices and the expected range. None if the session's record is not good enough."""
    rows = _checks(db, ev["from"])
    if not rows or rows[-1][0].time() < OLDEST or not vix:
        return None
    at, spot, votes, _ = rows[-1]
    strike = int(round(spot / 50) * 50)
    sign = lambda v: (v > 0) - (v < 0)
    calls = {k: sign(votes.get(k, 0)) for k in scoreboard.INDICATORS}
    calls["team"] = sign(sum(calls.values()))
    calls["rule"] = moves.positions([(t.hour * 3600 + t.minute * 60 + t.second, s, v, g) for t, s, v, g in rows])["rule"][-1]
    day = spot * vix * virtual.IV_FACTOR / 100 / math.sqrt(252)               # one standard deviation of one session
    try:
        hist = history(ev["day"])
    except Exception as e:
        logger.error(f"Special trade: no history: {e}")
        hist = None
    return {"at": at.isoformat(timespec="seconds"), "locked": now.isoformat(timespec="seconds"), "spot": round(spot, 2), "vix": round(vix, 2),
            "strike": strike, "expiry": ev["expiry"].isoformat(), "premium": _price(spot, strike, vix, at, ev["expiry"]), "calls": calls,
            "expect": {"gap": round(day * math.sqrt(1 - virtual.SESSION_SHARE)), "move": round(day)}, "history": hist, "marks": {}}


def _mark(p, spot, vix, at, late=False):
    return {"at": at.isoformat(timespec="seconds"), "spot": round(spot, 2), "late": late,
            "premium": _price(spot, p["strike"], vix or p["vix"], at, D.fromisoformat(p["expiry"]))}


def step(db, ev, spot, vix, price_at, now, history=_history):
    """One look at one event: lock it, mark it or close it when it is time. True if something was written."""
    row = db.query(SpecialEvent).filter(SpecialEvent.key == ev["key"]).first()
    today, t = now.date(), now.time()
    if row is None:
        after = today > ev["from"] or (today == ev["from"] and t >= LOCK_AT)
        before = today < ev["day"] or (today == ev["day"] and t < dt.time(9, 0))      # never once Monday has begun
        p = lock(db, ev, vix, now, history) if after and before else None
        if p:
            db.add(SpecialEvent(key=ev["key"], status="OPEN", payload=json.dumps(p)))
            db.commit()
        return bool(p)
    if row.status == "DONE":
        return False
    p, m = json.loads(row.payload), None
    if p["history"] is None and today < ev["day"]:                 # the source did not answer at first; past days only, so no hindsight
        try:
            p["history"] = history(ev["day"])
        except Exception as e:
            logger.error(f"Special trade: no history: {e}")
        if p["history"]:
            row.payload = json.dumps(p)
            db.commit()
            return True
    fresh = bool(spot and price_at and price_at.date() == today and 0 <= (now - price_at).total_seconds() + 120 <= config.PRICE_MAX_AGE_S + 120)
    for name, day, start, end in (("open", ev["day"], OPEN_AT, dt.time(9, 45)), ("close", ev["day"], CLOSE_AT, dt.time(15, 31)),
                                  ("expiry", ev["expiry"], EXPIRY_AT, dt.time(15, 20))):
        if name in p["marks"]:
            continue
        if today == day and start <= t <= end and fresh and price_at.time() >= dt.time(9, 15):
            m = _mark(p, spot, vix, now)
        elif today > day or (today == day and t > max(end, dt.time(15, 31))):          # the server was asleep: from the recorded checks
            seen = [r for r in _checks(db, day) if name != "expiry" or r[0].time() <= dt.time(15, 5)]
            r = seen[0 if name == "open" else -1] if seen else None
            m = _mark(p, r[1], None, r[0], late=True) if r else None
        else:
            m = None
        if m:
            p["marks"][name] = m
            row.payload = json.dumps(p)
            row.status = "DONE" if name == "expiry" else "CLOSED" if name == "close" else row.status
            db.commit()
            return True
    return False


def tick(factory, state):
    """Called by the price poller. Looks once a minute at most, and never disturbs the caller."""
    if not factory or time.time() < _state["next"]:
        return
    _state["next"] = time.time() + 60
    now = config.get_ist_now()
    todo = [e for e in EVENTS if e["from"] <= now.date() <= e["expiry"] + dt.timedelta(days=7)]
    if not todo:
        return
    db = factory()
    try:
        at = state.get("spot_time")
        at = dt.datetime.fromisoformat(at) if at else None
        for e in todo:
            if step(db, e, state.get("spot"), state.get("vix"), at, now):
                logger.info(f"Special trade {e['key']}: updated")
    except Exception as e:
        db.rollback()
        logger.error(f"Special trade error: {e}")
    finally:
        db.close()


def result(p, name):
    """Every call at one mark: did it go with NIFTY, and ₹ for one lot after costs."""
    m = p["marks"].get(name)
    if not m:
        return None
    slip, move = virtual.RULES["slippage_pts"], m["spot"] - p["spot"]

    def rs(opts):
        return round(sum((max(0.05, m["premium"][o] - slip) - p["premium"][o] - slip) * LOT - virtual._charges(p["premium"][o] + slip, m["premium"][o], LOT) for o in opts))
    out = {"both": {"side": 0, "with": rs(("CE", "PE")) > 0, "rs": rs(("CE", "PE"))}}
    for k, s in p["calls"].items():
        out[k] = {"side": s, "with": s * move > 0 if s else None, "rs": rs(("CE",) if s > 0 else ("PE",)) if s else None}
    return {"at": m["at"], "late": m["late"], "pts": round(move), "calls": out}


def read(db, prices=True):
    """All events, newest first. prices=False leaves every market price out (for the open report)."""
    have, out = {r.key: r for r in db.query(SpecialEvent).all()}, []
    for e in reversed(EVENTS):
        r = have.get(e["key"])
        x = {"key": e["key"], "from": e["from"].isoformat(), "day": e["day"].isoformat(), "expiry": e["expiry"].isoformat(), "status": r.status if r else "WAITING"}
        if r:
            p = json.loads(r.payload)
            x.update(at=p["at"], calls=p["calls"], expect=p["expect"], history=p["history"], results={n: result(p, n) for n in ("open", "close", "expiry")})
            if prices:
                slip = virtual.RULES["slippage_pts"]
                x.update({"spot": p["spot"], "strike": p["strike"], "vix": p["vix"], "premium": p["premium"],
                          "cost": {o: round((v + slip) * LOT) for o, v in p["premium"].items()}, "names": {k: {"hi": a, "en": b} for k, (a, b) in NAMES.items()}})
        out.append(x)
    return out
