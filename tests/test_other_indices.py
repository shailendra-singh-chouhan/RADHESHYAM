"""Records on BankNifty and Sensex: the late BSE feed and missed sessions."""
import datetime as dt
import json

import breakout
import replay
import scoreboard
import strategy
import virtual
from models import IndicatorCheck


def _rows(db, symbol):
    return [r for r in db.query(IndicatorCheck).order_by(IndicatorCheck.ts).all() if scoreboard._symbol(r) == symbol]


def _at(day, h, m, s=0):
    return virtual.IST.localize(dt.datetime.combine(day, dt.time(h, m, s)))


def _check(factory, symbol, candles, ctx, now):
    sig = strategy.compute_real_signal(candles, candles[-1][4], orb=strategy.orb_range(candles), publish=False)
    scoreboard.on_other(factory, symbol, sig, candles[-1][4], candles, ctx, 13.0, 25000.0, now=now)


def test_late_sensex_price_is_recorded_at_its_own_time(factory, market):
    days, data, ctxs = market
    day = days[-1]
    c = [x for x in data[day] if x[0] <= 12 * 3600]
    _check(factory, "sensex", c, ctxs[day], _at(day, 12, 15, 30))
    _check(factory, "banknifty", c, ctxs[day], _at(day, 12, 15, 30))     # NSE prices are never late: a stuck feed
    db = factory()
    assert len(_rows(db, "banknifty")) == 0
    row, = _rows(db, "sensex")
    assert virtual._aware(row.ts) == _at(day, 12, 1) and not row.rebuilt
    _check(factory, "sensex", c, ctxs[day], _at(day, 12, 18, 30))        # nothing newer has come
    assert len(_rows(factory(), "sensex")) == 1
    _check(factory, "sensex", c, ctxs[day], _at(day, 12, 40))            # too old: a stuck feed
    assert len(_rows(factory(), "sensex")) == 1
    later = [x for x in data[day] if x[0] <= 12 * 3600 + 1800]
    _check(factory, "sensex", later, ctxs[day], _at(day, 12, 45, 30))
    first = _rows(factory(), "sensex")[0]
    assert abs(first.after30 - (later[-1][4] - c[-1][4]) * 25000.0 / later[-1][4]) < 0.03


def test_missed_sessions_are_completed_once(factory, market, monkeypatch):
    days, data, ctxs = market
    now = _at(days[-1], 16, 12)
    monkeypatch.setattr(breakout, "contexts", lambda **k: ctxs)
    monkeypatch.setattr(replay, "fetch_month", lambda now=None, symbol=None: [(d, data[d], 13.0) for d in days[-2:]])
    db = factory()
    live = [_at(days[-1], 14, 0) + dt.timedelta(minutes=3 * i) for i in range(30)]
    for t in live:
        db.add(IndicatorCheck(ts=virtual._utc(t), spot=1.0, votes="{}", situation=json.dumps(["sym_sensex"]), rebuilt=False))
    db.commit()
    assert scoreboard.fill_gaps(factory, now) > 300
    rows = _rows(factory(), "sensex")
    times = [virtual._aware(r.ts) for r in rows]
    assert sum(not r.rebuilt for r in rows) == 30
    assert min(b - a for a, b in zip(times, times[1:])) > dt.timedelta(seconds=100)
    assert all(sum(t.astimezone(virtual.IST).date() == d for t in times) >= scoreboard.FULL_DAY for d in days[-2:])
    assert scoreboard.fill_gaps(factory, now) == 0
