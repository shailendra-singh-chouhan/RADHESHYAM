"""
GOAT PRO — परिस्थिति-फ़िल्टर (an indicator is never thrown out, only paused where it fails)

The owner's rule of 22 Dec 2026: when an indicator loses, do not replace it. Check it in every
situation and in every portfolio, then update only the situation in which it does not work.

INDICATOR ACCOUNTS. A situation is paused for an indicator only if ALL of this holds:
  1. enough evidence on NIFTY: 100+ checks from 5+ separate sessions;
  2. it went against the indicator by 2+ points on average, in the older half of those sessions AND in the newer half;
  3. the same on most of the three indices (NIFTY plus BankNifty or Sensex);
  4. its own account does not say otherwise (10+ trades there with a profit keep it on);
  5. the situation is a part of its record, not nearly all of it (over 80% would mean pausing the
     indicator itself).
Time of day and kind of market are judged together ("midday + choppy") when that pair has enough
evidence of its own. Votes go on being recorded while paused, so it reopens by itself.

PROOF BEFORE USE. walk_forward() replays the past: each day's filter is built only from the days
before it. The filter is applied only while the signals it would have stopped did worse than the
ones it let through, on two sessions of three and by a clear margin (t >= 1); otherwise it is shown but not used.

THE FIVE ACCOUNTS all trade one rule (breakout.py). It is frozen for its first 40 live decisions
(virtual.FREEZE); until then a weak situation is only shown. Its situations are judged on two years of
data (research.by_situation), again in an older and a newer part.

A day's filter is fixed before that day, from earlier days only. Every change is a row in
filter_changes; nothing is deleted.
"""

import datetime as dt
import json
import logging
import threading
from collections import defaultdict

import config
from models import FilterChange, IndicatorCheck, IndicatorTrade, LabRun

logger = logging.getLogger(__name__)

MIN_N, MIN_SESSIONS = 100, 5
MAX_SHARE = 0.8
MIN_TRADES = 10
MIN_LOSS = 2.0                   # average points against the indicator; less is noise
MIN_WF_T = 1.0                   # walk-forward: t-value of (let through - stopped), session by session
KEEP_DAYS = 120                  # calendar days of records used
WARMUP = 10                      # sessions before the first walk-forward day
TIMES, KINDS = ("morning", "midday", "afternoon"), ("trending", "choppy")
PAIRS = tuple(f"{t}+{k}" for t in TIMES for k in KINDS)
SYMS = (None, "banknifty", "sensex")
_lock = threading.Lock()
_cache = {"day": None, "data": None}
_plan = {"id": None, "blocked": []}


# ─── Judging ────────────────────────────────────────────────────────
def with_pairs(tags):
    t, k = next((x for x in TIMES if x in tags), None), next((x for x in KINDS if x in tags), None)
    return list(tags) + ([f"{t}+{k}"] if t and k else [])


def load(db, before):
    """Checks of the sessions before `before`: [(day, symbol, tags with pairs, votes, 30-minute move)]."""
    since = dt.datetime.combine(before - dt.timedelta(days=KEEP_DAYS), dt.time(0), dt.timezone.utc)
    rows = []
    for vs, ss, a, ts in db.query(IndicatorCheck.votes, IndicatorCheck.situation, IndicatorCheck.after30, IndicatorCheck.ts) \
            .filter(IndicatorCheck.after30.isnot(None), IndicatorCheck.ts >= since).all():
        if ts.date() >= before:                     # market hours fall on the same date in UTC
            continue
        tags = json.loads(ss)
        sym = next((s[4:] for s in tags if s.startswith("sym_")), None)
        rows.append((ts.date(), sym, with_pairs([s for s in tags if not s.startswith("sym_")]), json.loads(vs), a))
    return rows


def tally(rows):
    """{(indicator, situation, symbol): {day: [n, points]}}; situation 'all' is the whole record."""
    agg = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))
    for day, sym, tags, votes, a in rows:
        for k, x in votes.items():
            if x:
                for s in ["all"] + tags:
                    c = agg[(k, s, sym)][day]
                    c[0] += 1
                    c[1] += a * x
    return agg


def _avg(cells):
    n = sum(c[0] for c in cells)
    return (sum(c[1] for c in cells) / n if n else 0.0), n


def judge(agg, k, s, own=None):
    """One indicator in one situation. state: paused / on / watch (too little evidence yet)."""
    days = agg.get((k, s, None)) or {}
    pts, n = _avg(days.values())
    out = {"n": n, "sessions": len(days), "pts": round(pts, 1), "state": "watch"}
    if n < MIN_N or len(days) < MIN_SESSIONS:
        return out
    order = sorted(days)
    half = len(order) // 2
    old, new = _avg([days[d] for d in order[:half]])[0], _avg([days[d] for d in order[half:]])[0]
    others = {}
    for sym in SYMS[1:]:
        p, m = _avg((agg.get((k, s, sym)) or {}).values())
        if m >= MIN_N:
            others[sym] = round(p, 1)
    out.update(old=round(old, 1), new=round(new, 1), others=others, state="on")
    whole = _avg((agg.get((k, "all", None)) or {}).values())[1]
    if pts <= -MIN_LOSS and old < 0 and new < 0 and n <= MAX_SHARE * whole and (not others or any(p < 0 for p in others.values())) \
            and not (own and own[0] >= MIN_TRADES and own[1] > 0):
        out["state"] = "paused"
    return out


def build(agg, indicators, situations, own=None):
    """{indicator: {situation: verdict}} for every situation and time+kind pair."""
    return {k: {s: judge(agg, k, s, (own or {}).get((k, s))) for s in (*situations, *PAIRS)} for k in indicators}


def stopped_by(table, k, tags):
    """The situation that pauses this indicator now, or None."""
    t = table.get(k) or {}
    tags = with_pairs(tags) if not any("+" in x for x in tags) else tags
    pair = next((x for x in tags if "+" in x), None)
    if pair and t.get(pair, {}).get("state") in ("paused", "on"):       # the pair knows more than its two halves
        if t[pair]["state"] == "paused":
            return pair
        tags = [x for x in tags if x not in TIMES and x not in KINDS]
    return next((x for x in tags if t.get(x, {}).get("state") == "paused"), None)


def walk_forward(rows, indicators, situations):
    """Would the filter have helped? Each session is judged by a filter built from earlier ones only."""
    days = sorted({r[0] for r in rows})
    kept, cut, diffs = [0, 0.0], [0, 0.0], []
    for d in days[WARMUP:]:
        table = build(tally([r for r in rows if r[0] < d]), indicators, situations)
        a, b = [0, 0.0], [0, 0.0]
        for day, sym, tags, votes, move in rows:
            if day != d or sym:
                continue
            for k, x in votes.items():
                if x and k in table:
                    c = b if stopped_by(table, k, tags) else a
                    c[0] += 1
                    c[1] += move * x
        for tot, c in ((kept, a), (cut, b)):
            tot[0] += c[0]
            tot[1] += c[1]
        if a[0] and b[0]:
            diffs.append(a[1] / a[0] - b[1] / b[0])
    k, c = _avg([kept]), _avg([cut])
    used, better = len(diffs), sum(x > 0 for x in diffs)
    m = sum(diffs) / used if used else 0.0
    sd = (sum((x - m) ** 2 for x in diffs) / (used - 1)) ** 0.5 if used > 1 else 0.0
    t = m / (sd / used ** 0.5) if sd else 0.0
    return {"sessions": used, "better_sessions": better, "kept_n": k[1], "kept_pts": round(k[0], 1), "cut_n": c[1], "cut_pts": round(c[0], 1), "t": round(t, 2),
            "works": bool(used >= MIN_SESSIONS and c[1] >= MIN_N and c[0] < 0 and c[0] < k[0] and better * 3 >= used * 2 and t >= MIN_WF_T)}


# ─── The filter in force ────────────────────────────────────────────
def filter_day(now):
    """The session the filter is for: today until 15:46, then the next trading day."""
    d = now.date()
    if not config.is_trading_day(d) or now.time() >= dt.time(15, 46):
        d += dt.timedelta(days=1)
        while not config.is_trading_day(d):
            d += dt.timedelta(days=1)
    return d


def reset():
    _cache.update(day=None, data=None)


def current(db, now=None):
    """{"day", "table", "test", "active"} — made once per session, changes written to the register."""
    import scoreboard
    now = now or config.get_ist_now()
    day = filter_day(now)
    with _lock:
        if _cache["day"] == day:
            return _cache["data"]
        rows = load(db, day)
        own = defaultdict(lambda: [0, 0.0])
        for t in db.query(IndicatorTrade).filter(IndicatorTrade.status == "CLOSED").all():
            for s in with_pairs(json.loads(t.situation or "[]")):
                own[(t.account_key, s)][0] += 1
                own[(t.account_key, s)][1] += t.pnl_rs or 0
        table = build(tally(rows), scoreboard.INDICATORS, scoreboard.SITUATIONS, own)
        test = walk_forward(rows, scoreboard.INDICATORS, scoreboard.SITUATIONS)
        data = {"day": day, "table": table, "test": test, "active": test["works"]}
        if rows:
            _register(db, now, "indicator", {(k, s): v for k, t in table.items() for s, v in t.items() if v["state"] == "paused"},
                      {(k, s): v for k, t in table.items() for s, v in t.items()})
            _cache.update(day=day, data=data)
        return data


def _register(db, now, kind, paused, everything):
    """Write what was paused or reopened since the last time."""
    last = {}
    for r in db.query(FilterChange).filter(FilterChange.kind == kind).order_by(FilterChange.id).all():
        last[(r.indicator, r.situation)] = r.action
    ts = now.astimezone(dt.timezone.utc)
    for key, v in paused.items():
        if last.get(key) != "pause":
            db.add(FilterChange(ts=ts, kind=kind, indicator=key[0], situation=key[1], action="pause", payload=json.dumps(v)))
    for key, a in last.items():
        if a == "pause" and key not in paused:
            db.add(FilterChange(ts=ts, kind=kind, indicator=key[0], situation=key[1], action="open", payload=json.dumps(everything.get(key) or {})))
    db.commit()


# ─── The rule of the five plan accounts ─────────────────────────────
PLAN_SITUATIONS = {
    "at_11": ("11:15 पर टूटी", "broken at 11:15"), "later": ("12:15 या बाद में टूटी", "broken at 12:15 or later"),
    "wide": ("पहला घंटा बड़ा", "wide first hour"), "narrow": ("पहला घंटा छोटा", "narrow first hour"),
    "gap_with": ("सौदे की दिशा में बड़ा गैप", "big gap in the trade's direction"), "gap_against": ("उल्टी दिशा में बड़ा गैप", "big gap against the trade"),
    "no_gap": ("बिना बड़े गैप", "no big gap"),
    "up": ("ऊपर का सौदा", "long trade"), "down": ("नीचे का सौदा", "short trade"),
    "expiry": ("एक्सपायरी का दिन", "expiry day"), "eve": ("एक्सपायरी से एक दिन पहले", "day before expiry"),
    "vix_low": ("VIX 14 से नीचे", "VIX under 14"), "vix_high": ("VIX 14 या ऊपर", "VIX 14 or more"),
}


def plan_tags(side, end_s, first_range, adr, gap, vix, weekday, expiry_weekday=1):
    """Situation of one breakout signal. end_s: second of the day at which the hour closed."""
    out = ["at_11" if end_s <= 40500 else "later", "wide" if first_range >= 0.6 * adr else "narrow",
           "no_gap" if abs(gap) < 0.4 * adr else "gap_with" if gap * side > 0 else "gap_against", "up" if side > 0 else "down"]
    if weekday == expiry_weekday:
        out.append("expiry")
    elif weekday == (expiry_weekday - 1) % 7:
        out.append("eve")
    if vix:
        out.append("vix_low" if vix < 14 else "vix_high")
    return out


def plan_blocked(db):
    """Situations paused for the plan accounts, from the newest two-year research."""
    import simple
    if simple.frozen(db):                       # the rule stays as it is until virtual.FREEZE is over
        _plan.update(id=None, blocked=[])
        return []
    row = db.query(LabRun).filter(LabRun.payload.like('%"kind": "research"%')).order_by(LabRun.id.desc()).first()
    if row and row.id != _plan["id"]:
        cells = (json.loads(row.payload).get("situations") or {}).get("cells") or []
        paused = {("breakout60", c["key"]): c for c in cells if c["state"] == "paused"}
        if cells:
            _register(db, config.get_ist_now(), "plan", paused, {("breakout60", c["key"]): c for c in cells})
        _plan.update(id=row.id, blocked=[k[1] for k in paused])
    return _plan["blocked"]


def plan_gate(signal, blocked, candles, ctx, vix, day, sec):
    """Turn a breakout signal into WAIT when its situation is paused."""
    if not blocked or signal.get("signal") not in ("LONG", "SHORT") or not ctx or not candles:
        return signal
    v = signal["values"]
    tags = plan_tags(1 if signal["signal"] == "LONG" else -1, sec // 3600 * 3600 + 900, v["range_high"] - v["range_low"], ctx["adr"],
                     candles[0][1] - ctx["pc"], vix, day.weekday())
    hit = next((t for t in tags if t in blocked), None)
    if not hit:
        return signal
    hi, en = PLAN_SITUATIONS[hit]
    text = {"hi": f"संकेत आया, पर इस परिस्थिति में यह नियम दो साल से घाटे में है ({hi}) — सौदा नहीं",
            "en": f"signal came, but this rule has lost for two years in this situation ({en}) — no trade"}
    return dict(signal, signal="WAIT", confidence=0, checklist={}, note=text["en"], status=text)


# ─── For the page ───────────────────────────────────────────────────
def names(s):
    import scoreboard
    if "+" in s:
        a, b = (scoreboard.SITUATIONS[x] for x in s.split("+"))
        return {"hi": f"{a[0]} + {b[0]}", "en": f"{a[1]} + {b[1]}"}
    x = scoreboard.SITUATIONS.get(s) or PLAN_SITUATIONS.get(s)
    return {"hi": x[0], "en": x[1]} if x else {"hi": s, "en": s}


def page(db):
    import scoreboard
    import virtual
    cur = current(db)
    row = db.query(LabRun).filter(LabRun.payload.like('%"kind": "research"%')).order_by(LabRun.id.desc()).first()
    plan = (json.loads(row.payload).get("situations") if row else None) or None
    if plan:
        plan = dict(plan, cells=[dict(c, name=names(c["key"])) for c in plan["cells"]])
    log = [{"time": virtual._fmt_ts(r.ts), "kind": r.kind, "action": r.action, "situation": names(r.situation),
            "indicator": scoreboard._name(scoreboard.INDICATORS, r.indicator) or {"hi": "पाँचों खातों का नियम", "en": "Rule of the five accounts"},
            "why": json.loads(r.payload)} for r in db.query(FilterChange).order_by(FilterChange.id.desc()).limit(60).all()]
    return {"day": cur["day"].isoformat(), "active": cur["active"], "test": cur["test"], "plan": plan, "log": log,
            "indicators": {k: {"on": [s for s, v in t.items() if v["state"] == "on"], "watch": [s for s, v in t.items() if v["state"] == "watch"],
                               "paused": [dict(v, key=s, name=names(s)) for s, v in t.items() if v["state"] == "paused"]}
                           for k, t in cur["table"].items()}}
