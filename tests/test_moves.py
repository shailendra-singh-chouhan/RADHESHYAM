"""The yardstick: moves are found, a perfect and a reversed indicator score 100 and -100, chance scores 0."""
import datetime as dt
import json
import random

import moves
import virtual as V
from models import IndicatorCheck


def test_legs():
    up, down = [25000 + 5 * i for i in range(30)], [25145 - 5 * i for i in range(1, 40)]
    assert moves.legs(up + down) == [(0, 29, 1), (29, 68, -1)]
    assert moves.legs([25000 + (i % 3) for i in range(100)]) == []
    assert moves.legs(down) == [(0, 38, -1)]
    dip = [25000, 24990, 24970] + [24970 + 5 * i for i in range(1, 40)]        # too small a dip is not a move
    assert moves.legs(dip) == [(2, 41, 1)]


def _walk(seed, n=118):
    r, p, out, drift = random.Random(seed), 25000.0, [], 0.0
    for i in range(n):
        if i % 25 == 0:
            drift = r.choice([-6, 6])
        p += drift + r.gauss(0, 6)
        out.append(p)
    return out


def test_scores():
    r, tot = random.Random(1), {"ema": [0, 0], "macd": [0, 0], "rsi": [0, 0]}
    for seed in range(60):
        p = _walk(seed)
        truth = [0] * len(p)
        for a, b, d in moves.legs(p):
            truth[a:b] = [d] * (b - a)
        coin = r.choice([1, -1])
        s, legs = moves.score([(34560 + 180 * i, x, {"ema": truth[i], "macd": -truth[i], "rsi": coin}, ["day_up"]) for i, x in enumerate(p)])
        assert s["ema"]["with"] == len(legs) and s["macd"]["against"] == len(legs)
        for k in tot:
            tot[k][0] += s[k]["ride"]
            tot[k][1] += s[k]["of"]
    ride = {k: a / b * 100 for k, (a, b) in tot.items()}
    assert round(ride["ema"]) == 100 and round(ride["macd"]) == -100 and abs(ride["rsi"]) < 15


def test_rule_waits_for_the_hour():
    s = [(sec, 25000 + sec / 100, {"hour": 1}, ["day_up"]) for sec in range(34560, 55800, 180)]
    pos = moves.positions(s)["rule"]
    first = next(i for i, x in enumerate(pos) if x)
    assert 40500 <= s[first][0] < 40900 and all(pos[first:])
    assert not any(moves.positions([(a, b, c, ["day_down"]) for a, b, c, _ in s])["rule"])      # against the daily trend


def test_read(factory):
    db = factory()
    for k in range(6):
        d = dt.date(2026, 12, 14) + dt.timedelta(k if k < 5 else 7)
        for i, p in enumerate(_walk(k)):
            ts = V._utc(V.IST.localize(dt.datetime.combine(d, dt.time(9, 36))) + dt.timedelta(minutes=3 * i))
            db.add(IndicatorCheck(ts=ts, spot=p, votes=json.dumps({"ema": 1}), situation='["morning"]', rebuilt=True))
    db.commit()
    x = moves.read(db, V.IST.localize(dt.datetime(2026, 12, 21, 12, 0)))
    assert x["sessions"] == 5 and x["day"]["today"] and x["moves"] > 5         # today is not over: not in the total
    assert {c["key"] for c in x["list"]} >= {"ema", "team3", "team5", "rule"}
    for c in x["list"]:
        assert c["with"] + c["against"] + c["missed"] == x["moves"]
    assert [d["date"] for d in x["days"]][:2] == ["2026-12-21", "2026-12-18"] and len(x["days"]) == 6
    assert not x["days"][0]["over"] and all(d["over"] for d in x["days"][1:])
    assert sum(d["up"] + d["down"] for d in x["days"][1:]) == x["moves"] and x["days"][1]["live"] == 0
    for c in x["list"]:
        assert sum(r[1] for d in x["days"][1:] for r in d["list"] if r[0] == c["key"]) == c["with"]


def test_follow_has_no_hindsight():
    for k in range(20):
        p, seen = _walk(k), []
        moves.legs(p, seen=seen)
        assert len(seen) == len(p)
        for n in (30, 60, 90):                     # what was known then does not change when later prices arrive
            early = []
            moves.legs(p[:n], seen=early)
            assert early == seen[:n]
    assert moves.reach([[25000.0] * 50]) is None
    assert 0 < moves.reach([_walk(k) for k in range(20)])["left"] < 100
