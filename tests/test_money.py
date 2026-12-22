"""Every rupee of the virtual accounts can be explained; the filter does not see patterns in noise."""
import datetime as dt
import random

import breakout
import filters
import replay
import scoreboard as S
import simple
import strategy
import virtual as V
from models import IndicatorAccount, IndicatorTrade, Refill, VirtualAccount, VirtualTrade


def test_balances_add_up(factory, market):
    days, D, C = market
    db = factory()
    db.add(VirtualAccount(key="m1", start_capital=10000, equity=2500, peak_equity=10000, max_drawdown_pct=0))
    db.commit()
    filters.reset()
    now = None
    for d in days[-8:]:
        c = D[d]
        for i in range(1, 375):
            now = replay._at(d, c[i][0])
            V.on_price(factory, c[i - 1][4], 13.5, now)
            S.on_price(factory, c[i - 1][4], 13.5, now)
            if i >= 21 and i % 3 == 1:
                cs, spot = c[:i], c[i - 1][4]
                sig = strategy.compute_real_signal(cs, spot, orb=strategy.orb_range(cs), publish=False)
                tb = breakout.signal(cs, spot, C[d], c[i][0])
                V.on_signal(factory, tb, spot, cs, 13.5, now)
                S.on_check(factory, sig, tb, spot, cs, C[d], 13.5, now, bnf=S.bnf_vote(cs))
    db = factory()
    added = lambda kind, k: sum(r.amount for r in db.query(Refill).filter_by(kind=kind, account_key=k))
    assert db.query(IndicatorTrade).count() > 50 and db.query(IndicatorTrade).filter_by(status="OPEN").count() == 0
    for a in db.query(IndicatorAccount):
        pnl = sum(t.pnl_rs for t in db.query(IndicatorTrade).filter_by(account_key=a.key))
        assert abs(a.start_capital + pnl + added("indicator", a.key) - a.equity) < 0.05 and a.equity >= 0
    for a in db.query(VirtualAccount):
        pnl = sum(t.pnl_rs for t in db.query(VirtualTrade).filter_by(account_key=a.key))
        assert abs((2500 if a.key == "m1" else a.start_capital) + pnl + added("plan", a.key) - a.equity) < 0.05
    # five accounts, one decision
    assert simple.live_decisions(db)["n"] == len({t.entry_ts for t in db.query(VirtualTrade)})
    assert simple.proof(db)["proven"] is False
    s = V.summary(db, 25000, 13.5, now)
    assert len(s["accounts"]) == 5 and all(x["invested_rs"] >= x["start"] for x in s["accounts"])


def _rows(seed, plant):
    r, out = random.Random(seed), []
    for i in range(20):
        d = dt.date(2026, 11, 2) + dt.timedelta(i)
        for j in range(108):
            t, k, m = "morning" if j < 28 else "midday" if j < 68 else "afternoon", r.choice(["trending", "choppy"]), r.gauss(0, 20)
            v = {"ema": 1, "macd": r.choice([1, -1])}
            for sym in filters.SYMS:
                out.append((d, sym, filters.with_pairs([t, k, "day_up"]), v, m + r.gauss(0, 8) - (12 if plant and t == "midday" and k == "choppy" else 0)))
    return out


def test_filter_needs_a_real_pattern():
    works = lambda plant: sum(filters.walk_forward(_rows(s, plant), ["ema", "macd"], S.SITUATIONS)["works"] for s in range(12))
    assert works(True) == 12
    assert works(False) <= 3
