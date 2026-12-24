"""The special trade over a holiday: fixed before it, never after; marked and closed once; nothing else touched."""
import datetime as dt
import json

import virtual as V
import weekend as W
from models import IndicatorCheck, IndicatorTrade, SpecialEvent, VirtualTrade

EV = W.EVENTS[0]
at = lambda d, h, m: V.IST.localize(dt.datetime(2026, 12, d, h, m))
none = lambda day: None


def _day(db, d, start, end, drift, votes):
    for i in range(118):
        t = at(d, 9, 36) + dt.timedelta(minutes=3 * i)
        db.add(IndicatorCheck(ts=V._utc(t), spot=start + (end - start) * i / 117, votes=json.dumps(votes), situation='["day_down"]', rebuilt=False))
    db.commit()


def _go(db, now, spot=None, vix=13.0):
    return W.step(db, EV, spot, vix, now, now, history=none)


def test_whole_life(factory):
    db = factory()
    _day(db, 24, 25480, 25300, 0, {"ema": -1, "rsi": -1, "macd": 1, "hour": -1})
    assert not _go(db, at(24, 15, 20), 25300)                       # not before the session is over
    assert _go(db, at(24, 15, 32), 25300)
    p = json.loads(db.query(SpecialEvent).one().payload)
    assert p["spot"] == 25300 and p["strike"] == 25300 and p["calls"]["team"] == -1 and p["calls"]["rule"] == -1 and p["calls"]["orb"] == 0
    assert 60 < p["expect"]["gap"] < p["expect"]["move"] < 300 and 70 < p["premium"]["CE"] < 160
    assert not _go(db, at(24, 15, 40), 25900) and not _go(db, at(28, 9, 10), 25000)
    assert not W.step(db, EV, 25000, 13.0, at(24, 15, 30), at(28, 9, 17), history=none)     # an old price is not Monday's
    assert _go(db, at(28, 9, 17), 25100) and not _go(db, at(28, 9, 18), 25000)
    assert _go(db, at(28, 15, 25), 25500) and db.query(SpecialEvent).one().status == "CLOSED"
    assert _go(db, at(29, 15, 0), 25300) and db.query(SpecialEvent).one().status == "DONE"
    assert not _go(db, at(29, 15, 5), 26000)
    r = W.read(db)[0]["results"]
    assert r["open"]["pts"] == -200 and r["open"]["calls"]["ema"]["with"] and r["open"]["calls"]["ema"]["rs"] > 0
    assert r["close"]["pts"] == 200 and r["close"]["calls"]["ema"]["with"] is False and r["close"]["calls"]["macd"]["rs"] > 0
    assert r["expiry"]["pts"] == 0 and r["expiry"]["calls"]["both"]["rs"] < 0 and r["close"]["calls"]["orb"]["rs"] is None
    assert not any(k in json.dumps(W.read(db, prices=False)) for k in ('"spot"', '"strike"', '"premium"', '"vix"'))
    assert not db.query(VirtualTrade).count() and not db.query(IndicatorTrade).count()


def test_never_after_monday_began(factory):
    db = factory()
    _day(db, 24, 25480, 25300, 0, {"ema": 1})
    assert not _go(db, at(28, 9, 1), 25300) and not db.query(SpecialEvent).count()
    assert _go(db, at(27, 12, 0))                                   # a server that slept can still fix it on Sunday, at Thursday's price


def test_asleep_on_monday(factory):
    db = factory()
    _day(db, 24, 25480, 25300, 0, {"ema": 1})
    assert _go(db, at(24, 16, 0))
    _day(db, 28, 25400, 25450, 0, {})
    assert _go(db, at(28, 16, 0)) and _go(db, at(28, 16, 1)) and not _go(db, at(28, 16, 2))
    r = W.read(db)[0]["results"]
    assert r["open"]["pts"] == 100 and r["close"]["pts"] == 150 and r["open"]["late"] and r["close"]["late"]


def test_past_holidays():
    rows, d, p = [], dt.date(2020, 1, 1), 10000.0
    for i in range(200):
        gap = i % 5 == 4
        d += dt.timedelta(days=4 if gap else 1)
        o = p * (1.01 if gap else 1.002)
        rows.append((d, o, o * 1.001, o * 0.999, o))
        p = o
    x = W.past_holidays(rows)
    assert x["after"]["gap"] == 1.0 and x["other"]["gap"] == 0.2 and x["after"]["up"] == 100 and x["after"]["n"] == 40
