"""
GOAT PRO — पहली स्क्रीन के तीन जवाब (the three answers of the first screen)

1. What is the rule doing now?   2. How is my money, how much can be lost?   3. How often was the rule right?
The first two come from virtual.summary(); this module adds the third, honestly: how many live
decisions the CURRENT rule has, and what two years of past data say.
"""

import json

import config
import virtual
from models import IndicatorCheck, IndicatorTrade, LabRun, Refill, VirtualAccount, VirtualNote, VirtualTrade

PROOF_T = 2.0            # t-value from which an average is unlikely to be luck
_test = {"id": None, "data": None}


def live_decisions(db):
    """Trades taken by the current rule. The five accounts take the same trade, so it counts once."""
    ids = [n.trade_id for n in db.query(VirtualNote).filter(VirtualNote.run == 2).all()
           if json.loads(n.payload).get("model") == virtual.MODEL]
    one = {}
    for t in db.query(VirtualTrade).filter(VirtualTrade.id.in_(ids)).all() if ids else []:
        if t.status == "CLOSED":
            one.setdefault((t.entry_ts, t.direction), []).append((t.pnl_rs or 0) / max(t.lots or 1, 1))
    per_lot = [sum(v) / len(v) for v in one.values()]
    n = len(per_lot)
    return {"n": n, "wins": sum(x > 0 for x in per_lot), "avg": round(sum(per_lot) / n) if n else None}


def frozen(db):
    """The trading rule stays as it is until this many live decisions."""
    return live_decisions(db)["n"] < virtual.FREEZE["decisions"]


def past_test(db):
    row = db.query(LabRun.id).filter(LabRun.payload.like('%"kind": "research"%')).order_by(LabRun.id.desc()).first()
    if row and row.id != _test["id"]:
        s = json.loads(db.get(LabRun, row.id).payload).get("situations")
        a = (s or {}).get("all") or {}
        _test.update(id=row.id, data={"days": s["days"], "trades": a.get("n"), "win": a.get("win"), "avg": a.get("avg"),
                                      "t": a.get("t"), "max_dd": a.get("max_dd")} if s else None)
    return _test["data"]


def proof(db):
    live, test = live_decisions(db), past_test(db)
    proven = bool(test and test["t"] and test["t"] >= PROOF_T and live["n"] >= virtual.FREEZE["decisions"] and (live["avg"] or 0) > 0)
    return {"live": live, "need": virtual.FREEZE["decisions"], "since": virtual.FREEZE["since"], "test": test, "need_t": PROOF_T, "proven": proven}


def report(db):
    """Open to all (auth.OPEN): is the server working, what did the virtual accounts do today. No market prices."""
    import filters
    import moves
    import scoreboard
    import weekend
    from strategy import shared_state
    now = config.get_ist_now()
    today = now.date()
    trades = db.query(VirtualTrade).order_by(VirtualTrade.id.desc()).limit(40).all()
    ind = db.query(IndicatorTrade).order_by(IndicatorTrade.id.desc()).limit(200).all()
    start = virtual._utc(virtual.IST.localize(virtual.dt.datetime.combine(today, virtual.dt.time(0))))
    checks = dict.fromkeys(["nifty", *scoreboard.OTHERS], 0)          # each index apart: 110-120 on a full day
    for row in db.query(IndicatorCheck).filter(IndicatorCheck.rebuilt.is_(False), IndicatorCheck.ts >= start).all():
        sym = scoreboard._symbol(row) or "nifty"
        checks[sym] = checks.get(sym, 0) + 1
    flt = filters.current(db, now)
    mv = moves.read(db)
    per = {}
    for t in ind:
        if virtual._ist_day(t.entry_ts) == today:
            p = per.setdefault(t.account_key, {"trades": 0, "open": 0, "pnl": 0.0, "causes": {}, "situations": {}})
            p["trades"] += 1
            p["open"] += t.status == "OPEN"
            p["pnl"] = round(p["pnl"] + (t.pnl_rs or 0), 2)
            if t.cause:
                p["causes"][t.cause] = p["causes"].get(t.cause, 0) + 1
            for s in json.loads(t.situation or "[]"):
                p["situations"][s] = round(p["situations"].get(s, 0) + (t.pnl_rs or 0), 2)
    return {
        "as_of": now.isoformat(timespec="seconds"), "phase": config.market_phase(now)["key"], "model": virtual.MODEL,
        "price_time": shared_state.get("spot_time"), "candles_today": len(shared_state.get("candles") or []), "live_checks_today": checks.pop("nifty"), "live_checks_others": checks,
        "rule_status": virtual._last.get("status"), "proof": proof(db),
        "accounts": [{"key": a.key, "start": a.start_capital, "equity": round(a.equity, 2)} for a in db.query(VirtualAccount).all()],
        "trades_today": [{"account": t.account_key, "direction": t.direction, "lots": t.lots, "status": t.status, "pnl": t.pnl_rs,
                          "exit": t.exit_reason, "entry": virtual._fmt_ts(t.entry_ts)} for t in trades if virtual._ist_day(t.entry_ts) == today],
        "indicators_today": per,
        "money_added": [{"account": r.account_key, "time": virtual._fmt_ts(r.ts), "amount": r.amount, "main": json.loads(r.payload).get("main"),
                         "bad_situation": json.loads(r.payload).get("bad_situation")} for r in db.query(Refill).order_by(Refill.id.desc()).limit(20).all()],
        "filter": {"day": flt["day"].isoformat(), "active": flt["active"], "test": flt["test"],
                   "weak": {k: [s for s, v in t.items() if v["state"] == "paused"] for k, t in flt["table"].items()}},
        "moves": {"sessions": mv["sessions"], "count": mv["moves"], "last_day": mv["day"] and {"date": mv["day"]["date"], "count": len(mv["day"]["moves"]),
                  "list": {c["key"]: [c["with"], c["against"], c["missed"], c["ride"]] for c in mv["day"]["list"]}},
                  "all": {c["key"]: {x: c[x] for x in ("with", "against", "missed", "ride", "old", "new", "good_days", "t")} for c in mv["list"]},
                  "reach": mv["reach"], "days": [{x: d[x] for x in ("date", "over", "checks", "live", "up", "down", "situations")} | {"list": {c[0]: c[1:] for c in d["list"]}}
                                                 for d in mv["days"][:10]]},
        "special": weekend.read(db, prices=False),
        "indicators_known": list(scoreboard.INDICATORS),
    }
