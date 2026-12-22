"""The trading rule: frozen numbers, dates, sizing, and the live code against the two-year research code."""
import datetime as dt
import hashlib
import json

import breakout
import config
import replay
import research
import virtual as V


def at(*a):
    return V.IST.localize(dt.datetime(*a))


def test_rule_is_frozen():
    """Change this only when virtual.FREEZE is over or the owner has said yes; then also change virtual.MODEL."""
    numbers = {"rules": V.RULES, "model": V.MODEL, "breakout": [breakout.OPEN, breakout.HOUR, breakout.WINDOW_S, breakout.STOP_ADR]}
    assert hashlib.sha256(json.dumps(numbers, sort_keys=True).encode()).hexdigest()[:16] == "b672e5b825edc7d4"


def test_auto_trade_is_off():
    assert config.AUTO_TRADE_ENABLED is False


def test_expiry_and_holidays():
    for now, exp, contract in (((2026, 12, 23, 10, 0), (2026, 12, 29), (2026, 12, 29)), ((2026, 12, 29, 14, 15), (2026, 12, 29), (2027, 1, 5)),
                               ((2027, 1, 25, 11, 0), (2027, 1, 25), (2027, 1, 25)), ((2027, 1, 25, 14, 15), (2027, 1, 25), (2027, 2, 2))):
        assert V.next_expiry(at(*now)) == dt.date(*exp)
        assert V.contract_expiry(at(*now)) == dt.date(*contract)
    assert config.market_phase(at(2026, 12, 25, 11, 0))["key"] == "HOLIDAY"
    assert V._next_session(at(2026, 12, 24, 16, 0)) == dt.date(2026, 12, 28)


def test_bank_topup():
    assert V.topup(13641, 10000, 11538) == (0.0, 0)
    assert V.topup(6500, 10000, 8300) == (2500.0, 25)
    assert V.topup(3000, 10000, 8300) == (10000.0, 100)
    amount, _ = V.topup(100, 10000, 15000)
    assert 100 + amount >= 15000


def test_one_trade_never_costs_more_than_the_balance():
    for eq in (9000, 13641, 28641, 63641, 413898):
        p, _ = V.plan_trade(eq, "SHORT", 25465, 25, 13.3, at(2026, 12, 23, 11, 16), stop_pts=60)
        assert p["need"] <= eq and p["lots"] >= 1
    assert V.plan_trade(3000, "LONG", 25465, 25, 13.3, at(2026, 12, 23, 11, 16), stop_pts=60) == (None, "cash")


def test_live_signal_equals_research(market):
    days, D, C = market
    replay.CTX.update(C)
    hourly = {}
    for d in days:
        bars = {}
        for x in D[d]:
            s = 33300 + (x[0] - 33300) // 3600 * 3600
            b = bars.setdefault(s, [s, x[1], x[2], x[3], x[4]])
            b[2], b[3], b[4] = max(b[2], x[2]), min(b[3], x[3]), x[4]
        hourly[d] = [tuple(b) for b in bars.values()]
    n = 0
    for x in research.prepare(hourly, {days[0]: 13.5}, 60):
        if x["day"] not in C:
            continue
        r = research.orb(x, trend=True)
        want = r[0] if r and r[1] <= 4 else None
        s = [z[1]["signal"] for z in replay.breakout_checks(x["day"], D[x["day"]]) if z[1]["signal"] != "WAIT"]
        assert (None if not s else 1 if s[0] == "LONG" else -1) == want
        n += 1
    assert n > 50
