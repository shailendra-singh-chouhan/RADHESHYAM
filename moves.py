"""
GOAT PRO — चाल का साथ (how much of the market's moves did each indicator ride)

The owner's target since 23 Dec 2026: not the percentage of money, but how many of the market's
moves the indicators and rules go along with.

MOVE. One leg of the day: NIFTY goes at least 0.25% (about 65 points) one way before it turns back
by as much. Legs are found afterwards, so this is a report card, never a signal.
For every leg and every indicator:
    with      it rode at least half of the leg (points gained while voting right, less points lost
              while voting wrong)
    against   the same, the wrong way round
    missed    neither: silent, late, or flipping about
RIDE %. Points gained by following every vote through the whole session, less points lost, out of
the points of all legs. A coin toss gives 0 and so does any indicator on prices without a pattern
(tested); being with every move all the way gives 100. This is the number to raise: "with" alone
can be luck, because the moves are only known afterwards. t >= 2 over the sessions: probably not luck.

The record starts at 9:36 (the indicators need 21 minutes of prices).
"""

import json
import time
from collections import defaultdict

import config
import virtual
from models import IndicatorCheck

STEP = 0.0025                    # size of a move, as a part of the price
HALF = 0.5
MIN_SESSIONS = 5
KEEP_DAYS = 120
TEAMS = {"team3": 3, "team5": 5}
RULES = {
    "team3": ("सब इंडिकेटर मिलकर (3 का बहुमत)", "All indicators together (lead of 3)"),
    "team5": ("सब इंडिकेटर मिलकर (5 का बहुमत)", "All indicators together (lead of 5)"),
    "rule": ("पाँचों खातों का नियम (स्टॉप बिना)", "Rule of the five accounts (without its stop)"),
}
_cache = {"at": 0.0, "data": None}


def legs(prices, step=STEP, seen=None):
    """[(start index, end index, direction)] of the moves in one session.
    seen: a list that gets, for every price, the direction that could be known at that moment (no hindsight)."""
    out, lo, hi, d, start = [], 0, 0, 0, 0
    for i, p in enumerate(prices):
        if p > prices[hi]:
            hi = i
        if p < prices[lo]:
            lo = i
        size = step * prices[0]
        if d >= 0 and prices[hi] - p >= size and (d or hi < i):
            if d or prices[hi] - prices[start] >= size:
                out.append((start, hi, 1))
            start, d, lo = hi, -1, i
        elif d <= 0 and p - prices[lo] >= size and (d or lo < i):
            if d or prices[start] - prices[lo] >= size:
                out.append((start, lo, -1))
            start, d, hi = lo, 1, i
        if seen is not None:
            seen.append(d)
    end = hi if d > 0 else lo
    if d and abs(prices[end] - prices[start]) >= size:
        out.append((start, end, d))
    return out


def positions(session):
    """{name: [vote at every check]} for the indicators, the teams and the accounts' rule."""
    import scoreboard
    pos = {k: [v.get(k, 0) for _, _, v, _ in session] for k in scoreboard.INDICATORS}
    total = [sum(pos[k][i] for k in scoreboard.INDICATORS) for i in range(len(session))]
    for t, need in TEAMS.items():
        pos[t] = [1 if x >= need else -1 if x <= -need else 0 for x in total]
    rule, side, done, hours = [], 0, False, [40500, 44100, 47700, 51300]     # 11:15, 12:15, 13:15, 14:15
    for sec, _, v, tags in session:
        while hours and sec >= hours[0] and not done:
            h = hours.pop(0)
            if sec - h < 400 and v.get("hour"):
                done = True
                side = v["hour"] if (v["hour"] > 0) == ("day_up" in tags) else 0
        rule.append(side)
    pos["rule"] = rule
    return pos


def score(session):
    """{name: {with, against, missed, ride, by situation}} and the legs of one session."""
    prices = [p for _, p, _, _ in session]
    found = legs(prices)
    pos, out = positions(session), {}
    whole = sum(abs(prices[b] - prices[a]) for a, b, _ in found)
    for k, v in pos.items():
        r = {"with": 0, "against": 0, "missed": 0, "ride": 0.0, "of": whole, "tags": defaultdict(lambda: [0.0, 0.0])}
        for a, b, d in found:
            got, size = 0.0, abs(prices[b] - prices[a])
            for i in range(a, b):
                step = prices[i + 1] - prices[i]
                got += v[i] * step
                for t in session[i][3]:
                    r["tags"][t][1] += d * step
            r["with" if got >= HALF * size else "against" if got <= -HALF * size else "missed"] += 1
        for i in range(len(prices) - 1):           # the whole session, also between the moves: no hindsight in this number
            r["ride"] += v[i] * (prices[i + 1] - prices[i])
            for t in session[i][3]:
                r["tags"][t][0] += v[i] * (prices[i + 1] - prices[i])
        out[k] = r
    return out, found


def reach(all_prices):
    """What is possible in practice, over the sessions.
    left     part of the points still to come when a move is first big enough to be seen
    follow   ride % of simply going with the last move seen, known at that moment: the bar for every indicator"""
    whole = left = got = 0.0
    for prices in all_prices:
        seen = []
        for a, b, _ in legs(prices, seen=seen):
            size = abs(prices[b] - prices[a])
            whole += size
            left += max(0.0, size - STEP * prices[0])
        got += sum(seen[i] * (prices[i + 1] - prices[i]) for i in range(len(prices) - 1))
    return {"left": round(left / whole * 100), "follow": round(got / whole * 100)} if whole else None


def sessions(db, now, live=None):
    """{symbol: {day: [(second of the day, price, votes, tags)]}} from the recorded checks.
    live: a dict that gets {day: NIFTY checks made live, not filled in later}."""
    since = virtual._utc(now - virtual.dt.timedelta(days=KEEP_DAYS))
    out = defaultdict(lambda: defaultdict(list))
    for ts, spot, vs, ss, rebuilt in db.query(IndicatorCheck.ts, IndicatorCheck.spot, IndicatorCheck.votes, IndicatorCheck.situation, IndicatorCheck.rebuilt) \
            .filter(IndicatorCheck.ts >= since).order_by(IndicatorCheck.ts).all():
        t = virtual._aware(ts).astimezone(virtual.IST)
        tags = json.loads(ss)
        sym = next((s[4:] for s in tags if s.startswith("sym_")), "nifty")
        out[sym][t.date()].append((t.hour * 3600 + t.minute * 60 + t.second, spot, json.loads(vs), [s for s in tags if not s.startswith("sym_")]))
        if live is not None and sym == "nifty" and not rebuilt:
            live[t.date()] = live.get(t.date(), 0) + 1
    return out


def _sum(rows):
    of = sum(r["of"] for r in rows)
    return {"with": sum(r["with"] for r in rows), "against": sum(r["against"] for r in rows), "missed": sum(r["missed"] for r in rows),
            "ride": round(sum(r["ride"] for r in rows) / of * 100) if of else None}


def _t(rows):
    """Is the ride steady over the sessions? 2 or more is unlikely to be luck."""
    x = [r["ride"] for r in rows]
    n = len(x)
    m = sum(x) / n if n else 0.0
    sd = (sum((v - m) ** 2 for v in x) / (n - 1)) ** 0.5 if n > 1 else 0.0
    return round(m / (sd / n ** 0.5), 1) if sd else 0.0


def read(db, now=None):
    import scoreboard
    if now is None and _cache["data"] and time.time() - _cache["at"] < 90:
        return _cache["data"]
    fixed, now = now is not None, now or config.get_ist_now()
    live = {}
    data = sessions(db, now, live)
    days = sorted(data["nifty"])
    per, found = {}, {}
    for d in days:
        if len(data["nifty"][d]) >= 5:
            per[d], found[d] = score(data["nifty"][d])
    past = [d for d in per if d != now.date() or now.time() >= virtual.dt.time(15, 31)]
    others = {s: [score(x)[0] for x in data[s].values() if len(x) >= 5] for s in scoreboard.OTHERS if s in data}
    names = dict(scoreboard.INDICATORS, **RULES)
    out = []
    for k in names:
        rows = [per[d][k] for d in past]
        half = len(rows) // 2
        c = dict(_sum(rows), key=k, name=scoreboard._name(names, k), kind="rule" if k in RULES else "indicator",
                 old=_sum(rows[:half])["ride"], new=_sum(rows[half:])["ride"],
                 t=_t(rows), good_days=sum(r["ride"] > 0 for r in rows), days=len(rows),
                 others={s: _sum([r[k] for r in rs])["ride"] for s, rs in others.items()} if k not in ("bnf", "team3", "team5") else {})
        tags = {}
        for s in scoreboard.SITUATIONS:
            seen = [r["tags"][s] for r in rows if s in r["tags"] and r["tags"][s][1]]
            whole = sum(x[1] for x in seen)
            if len(seen) >= MIN_SESSIONS and whole > 0:
                tags[s] = round(sum(x[0] for x in seen) / whole * 100)
        c["situations"] = [{"key": s, "name": scoreboard._name(scoreboard.SITUATIONS, s), "ride": x} for s, x in sorted(tags.items(), key=lambda z: -z[1])]
        out.append(c)
    out.sort(key=lambda c: -(c["ride"] if c["ride"] is not None else -999))
    last = max(per) if per else None
    points = data["nifty"][last] if last else []
    history = [{"date": d.isoformat(), "today": d == now.date(), "over": d in past, "checks": len(data["nifty"][d]), "live": live.get(d, 0),
                "up": sum(x[2] > 0 for x in found[d]), "down": sum(x[2] < 0 for x in found[d]),
                "situations": [s for s in scoreboard.SITUATIONS if sum(s in x[3] for x in data["nifty"][d]) * 2 > len(data["nifty"][d])],
                "list": sorted(([k] + [_sum([per[d][k]])[x] for x in ("with", "against", "missed", "ride")] for k in names),
                               key=lambda c: -(c[4] if c[4] is not None else -999))} for d in sorted(per, reverse=True)]
    data = {"step_pct": STEP * 100, "sessions": len(past), "moves": sum(len(found[d]) for d in past), "list": out, "day": None,
            "days": history, "reach": reach([[p for _, p, _, _ in data["nifty"][d]] for d in past])}
    if last:
        s = points
        data["day"] = {"date": last.isoformat(), "today": last == now.date(),
                       "moves": [{"from": _clock(s[a][0]), "to": _clock(s[b][0]), "dir": d, "pts": round(abs(s[b][1] - s[a][1]))} for a, b, d in found[last]],
                       "list": sorted([dict(_sum([per[last][k]]), key=k, name=scoreboard._name(names, k)) for k in names], key=lambda c: -(c["ride"] if c["ride"] is not None else -999))}
    if not fixed:
        _cache.update(at=time.time(), data=data)
    return data


def _clock(sec):
    return f"{sec // 3600}:{sec % 3600 // 60:02d}"
