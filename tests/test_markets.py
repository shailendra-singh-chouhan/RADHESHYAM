"""One rule on many markets: the same decisions as the accounts' rule, honest exits, nothing counted twice."""
import datetime as dt

import breakout
import markets
from config import IST
from models import MarketTrade


def _hourly(candles, day):
    rows = [(IST.localize(dt.datetime.combine(day, dt.time(0))) + dt.timedelta(seconds=c[0]), *c[1:]) for c in candles]
    return markets.to_sessions(rows, "index")[day]


CTX = {"pc": 110.0, "ema20": 100.0, "adr": 8.0}      # daily trend up, stop 2 points


def _bars(*closes, lo=None, hi=None):
    return {n: [c, (hi or {}).get(n, c + .1), (lo or {}).get(n, c - .1), c] for n, c in enumerate(closes)}


def test_same_decision_as_the_accounts_rule(market):
    days, data, ctxs = market
    trades = 0
    for d in days[25:]:
        r = markets.session(_hourly(data[d], d), ctxs[d], "index", 99)
        got = None
        for h in range(2, 6):
            now = breakout.OPEN + h * 3600
            cs = [c for c in data[d] if c[0] < now]
            s = breakout.signal(cs, cs[-1][4], ctxs[d], now + 5)
            if s["signal"] != "WAIT":
                got = (1 if s["signal"] == "LONG" else -1, h, s["stop_pts"])
                break
        assert (got is None) == (r["state"] != "closed"), d
        if got:
            trades += 1
            assert (r["side"], r["hour"]) == got[:2] and abs(abs(r["entry"] - r["stop"]) - got[2]) < .01
    assert trades > 10


def test_exits():
    r = markets.session(_bars(100, 100, 105, 106, 107, 108, 109), CTX, "index", 99)
    assert (r["side"], r["hour"], r["entry"], r["exit"], r["why"]) == (1, 3, 105, 108, "end")      # out at 15:15
    assert abs(r["gross_pct"] - 3 / 105 * 100) < 1e-9 and abs(r["net_pct"] - r["gross_pct"] + .07) < 1e-9
    r = markets.session(_bars(100, 100, 105, 106, 107, 108, lo={3: 102}), CTX, "index", 99)
    assert (r["exit"], r["why"]) == (103, "stop")
    r = markets.session(_bars(100, 100, 105, 101, 107, 108), CTX, "index", 99)
    assert (r["exit"], r["why"]) == (101, "stop")                                                  # opened below the stop: the worse price


def test_no_trade_states():
    s = lambda b, done=99, ctx=CTX: markets.session(b, ctx, "index", done)["state"]
    assert s(_bars(100, 100, 95, 95, 95, 95)) == "against"
    assert s(_bars(100, 100, 100, 100, 100, 200)) == "none"                                         # too late to enter
    assert s(_bars(100, 105), done=1) == "waiting" and s(_bars(100), done=0) == "forming"           # an unfinished hour decides nothing
    assert s(_bars(100, 100, 105, 106), done=3) == "open"
    gap = _bars(100, 100, 105, 106, 107, 108)
    del gap[1]
    assert s(gap) == "nodata" and s(gap, ctx=None) == "nodata"


def test_yahoo_rows_and_delay():
    d = dt.date(2026, 12, 28)
    t = lambda h, m: IST.localize(dt.datetime.combine(d, dt.time(h, m)))
    s = markets.to_sessions([(t(9, 15), 1, 2, 1, 2), (t(9, 40), 2, 5, 2, 4), (t(15, 15), 4, 4, 4, 4), (t(15, 30), 9, 9, 9, 9)], "index")[d]
    assert s == {0: [1, 5, 1, 4], 6: [4, 4, 4, 4]}
    s = markets.to_sessions([(t(8, 30), 1, 1, 1, 1), (t(9, 30), 1, 1, 1, 1), (t(21, 30), 2, 2, 2, 2), (t(22, 30), 3, 3, 3, 3)], "commodity")[d]
    assert sorted(s) == [0, 12]
    assert markets.hours_done(d, "nifty", t(10, 18)) == 1 and markets.hours_done(d, "sensex", t(10, 18)) == 0


def test_recorded_once_and_live_from_start(factory, monkeypatch):
    start = markets.START
    days = [d for d in (start - dt.timedelta(days=60) + dt.timedelta(days=i) for i in range(64)) if d.weekday() < 5]
    # quiet rising days, each with a break upwards at the third hour
    ss = {d: {n: [c, c + .5, c - .5, c] for n, c in enumerate([k + x for x in (0, 0, 2, 3, 4, 5, 5)])} for k, d in zip(range(100, 200), days)}
    monkeypatch.setattr(markets, "fetch", lambda key, period: ss)
    monkeypatch.setitem(markets._state, "history", None)
    monkeypatch.setitem(markets._state, "final", {})
    now = IST.localize(dt.datetime.combine(days[-1], dt.time(23, 0)))
    n = markets.build_history(factory, now)
    assert n and markets.build_history(factory, now) == 0
    markets.refresh(factory, now)
    markets.refresh(factory, now)
    db = factory()
    assert all(r.live == (r.day >= start) for r in db.query(MarketTrade).all())
    live = [d for d in days if d >= start]
    x = markets.read(db)
    assert x["live"]["all"]["n"] == len(live) * len(markets.MARKETS) and x["live"]["all"]["days"] == len(live)
    assert x["history"]["others"]["n"] == n - n // len(markets.MARKETS) and x["proven"]
    assert x["today"]["crude"]["state"] in ("open", "closed") and x["today"]["nifty"]["state"] == "closed"


def test_proof_counts_days_not_trades():
    d = dt.date(2027, 1, 4)
    same = [(d + dt.timedelta(days=i), v, v) for i, v in enumerate((1.0, -.5, .8, .2)) for _ in range(15)]
    one = [(d + dt.timedelta(days=i), v, v) for i, v in enumerate((1.0, -.5, .8, .2))]
    assert markets.stats(same)["t"] == markets.stats(one)["t"] and markets.stats(same)["n"] == 60


def test_the_list():
    assert len(markets.NIFTY50) == 50 and len(markets.MARKETS) == 58
    assert "WIPRO" not in markets.NIFTY50 and markets.MARKETS["m&m"][0] == "M&M.NS"


def test_decided_markets_are_not_fetched_again(factory, monkeypatch):
    calls, d = [], markets.START
    monkeypatch.setattr(markets, "contexts", lambda ss, today: {today: CTX})
    monkeypatch.setattr(markets, "fetch", lambda key, period: calls.append(key) or {d: _bars(100, 100, 95, 95) if key == "nifty" else _bars(100, 100, 105, 106)})
    monkeypatch.setitem(markets._state, "final", {})
    now = IST.localize(dt.datetime.combine(d, dt.time(13, 20)))
    markets.refresh(factory, now)
    calls.clear()
    seen = markets.refresh(factory, now)
    assert "nifty" not in calls and "tcs" in calls and seen["nifty"]["state"] == "against" and seen["tcs"]["state"] == "open"


def test_a_good_week_alone_is_no_pass(factory, monkeypatch):
    monkeypatch.setitem(markets._state, "history", None)
    db = factory()
    for i in range(30):
        for k in markets.MARKETS:
            live = i >= 26
            d = (markets.START if live else dt.date(2026, 11, 1)) + dt.timedelta(days=i - 26 if live else i)
            v = 1.0 if live else (-.5, .3)[i % 2]
            db.add(MarketTrade(market=k, day=d, live=live, side=1, hour=2, entry=1, stop=1, exit=1, why="end", risk_pct=1, gross_pct=v, net_pct=v))
    db.commit()
    x = markets.read(db)
    assert x["week"]["rs"] == 1000 and x["history"]["others"]["net"] < 0 and not x["proven"]
