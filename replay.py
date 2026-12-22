"""
GOAT PRO — परख-प्रयोगशाला (replay lab)

Replays the last few trading days, minute by minute, through the SAME code the server
runs live: strategy.compute_real_signal() for the engine (every 3 minutes, with the
day's opening range) and virtual.on_signal() / virtual.on_price() for the five virtual
accounts (4 price checks a minute, like the 15-second poller). Each day is replayed
twice — with the live rules and with one other rule set (a candidate, or the previous
rules after a change) — and each replay has its own throw-away in-memory database, so
the live accounts are never touched.

Why: on 21 Dec 2026 rules were changed in the middle of the day after three losing
trades, without testing; a replay later showed the change hardly helped. From now on a
rule change goes live only after it has done better here over several days.

Deep replay (run_deep, POST /api/lab/deep, by hand): about a month of 1-minute data as one
continuous run, balances and open trades carried from day to day, several candidates, and
three different engine timings (the 3-minute check falling on another minute) — because one
trade's luck changes with the minute the check falls on.

Honest limits: option prices are Black-Scholes estimates with that day's opening India
VIX; one price path per minute (open, low/high, close) stands in for the 15-second
polls; every day starts from fresh balances; Yahoo gives 1-minute data for about the
last 7 calendar days only. Nothing here is advice to buy or sell anything.

Runs by itself once a day after 15:55 IST, and on POST /api/lab/run outside market
hours (never between 9:00 and 15:35 on a weekday, so the live engine keeps the CPU).
"""

import datetime as dt
import json
import logging
import threading
import time

import yfinance as yf
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import config
from config import IST
import breakout
import filters
import virtual
from models import Base, LabRun, VirtualAccount, VirtualTrade

logger = logging.getLogger(__name__)

DAYS = 5                   # trading days to replay
PHASE = 1                  # which minute of each 3-minute engine cycle the check falls on
REPORT_MINUTES = 30        # report card: was NIFTY on the signal's side this long after it?
AUTO_AFTER = (15, 55)      # daily run, after the 15:50 brief
QUIET_FROM, QUIET_UNTIL = dt.time(9, 0), dt.time(15, 35)   # no lab runs in this window on weekdays
MIN_GAP_S = 15 * 60        # manual runs at most every 15 minutes
KEEP_RUNS = 30
OPEN_SEC = (9 * 60 + 15) * 60
CLOSE_SEC = (15 * 60 + 30) * 60

# A second rule set to replay beside the live one, or None. None since 22 Dec 2026: the lab only
# shows how the live rule would have done; better ideas are looked for by research.py on two years
# of data. To test a candidate, put {"key": "alt", "role": "candidate", "label", "rules", "about"} here.
ALT = None
LIVE = {"key": "live", "role": "live", "label": {"hi": "अभी के नियम", "en": "Live rules"}, "rules": {}, "about": None}

_state = {"running": False, "trigger": None, "started_at": None, "started_ts": 0.0, "step": None,
          "error": None, "finished_at": None}
_state_lock = threading.Lock()
_last_auto_day = None
_last_search_day = None


# ─── Data ───────────────────────────────────────────────────────────
def fetch_days(n_days=DAYS, now=None):
    """[(date, candles, vix)] for the last n full NIFTY sessions in Yahoo's 1-minute data.
    candles: [(seconds_since_midnight, o, h, l, c), ...] from 9:15 to 15:30 IST."""
    now = now or config.get_ist_now()
    hist = yf.Ticker(config.SYMBOLS.get("nifty", "^NSEI")).history(period="7d", interval="1m")
    by_day = {}
    for idx, row in hist.iterrows():
        t = idx.tz_convert(IST) if getattr(idx, "tzinfo", None) else IST.localize(idx)
        sec = t.hour * 3600 + t.minute * 60
        if OPEN_SEC <= sec <= CLOSE_SEC:
            by_day.setdefault(t.date(), {})[sec] = (sec, float(row["Open"]), float(row["High"]),
                                                     float(row["Low"]), float(row["Close"]))
    vix = {}
    try:
        vh = yf.Ticker(config.SYMBOLS.get("vix", "^INDIAVIX")).history(period="1mo", interval="1d")
        for idx, row in vh.iterrows():
            d = idx.tz_convert(IST).date() if getattr(idx, "tzinfo", None) else idx.date()
            vix[d] = round(float(row["Open"]), 2)
    except Exception as e:
        logger.error(f"Lab: VIX history error: {e}")
    days = []
    for d in sorted(by_day):
        if d == now.date() and now.time() < dt.time(15, 31):
            continue                                  # today's session is not finished
        candles = [by_day[d][s] for s in sorted(by_day[d])]
        if len(candles) >= 300:                       # full sessions only
            days.append((d, candles, vix.get(d)))
    return days[-n_days:]


# ─── One day ────────────────────────────────────────────────────────
def engine_checks(candles, phase=PHASE):
    """The engine's checks for one day: [(index, signal, spot)], every 3 minutes from the 22nd candle."""
    import strategy
    checks = []
    for i in range(21, len(candles)):
        if (candles[i][0] // 60 - phase) % 3:
            continue
        cs = candles[:i]
        spot = cs[-1][4]
        sig = strategy.compute_real_signal(cs, spot, orb=strategy.orb_range(cs), publish=False)
        checks.append((i, sig, spot))
    return checks


CTX = {}     # {date: daily context} for breakout.py, filled by load_contexts()


def load_contexts():
    CTX.update(breakout.contexts(period="1y"))


def breakout_checks(day, candles, phase=PHASE, vix=None):
    """Like engine_checks, for the first-hour breakout rule with its paused situations."""
    out = []
    for i in range(21, len(candles)):
        if (candles[i][0] // 60 - phase) % 3:
            continue
        cs = candles[:i]
        sig = breakout.signal(cs, cs[-1][4], CTX.get(day), candles[i][0])
        out.append((i, filters.plan_gate(sig, filters._plan["blocked"], cs, CTX.get(day), vix, day, candles[i][0]), cs[-1][4]))
    return out


def _uses_breakout(rules):
    return dict(virtual.RULES, **(rules or {})).get("engine") == "breakout60"


def _at(day, sec):
    return IST.localize(dt.datetime.combine(day, dt.time(sec // 3600, sec // 60 % 60, sec % 60)))


def virtual_day(day, candles, checks, vix, rules):
    """Replay the five virtual accounts for one day with a rule set; fresh balances."""
    R = dict(virtual.RULES)
    R.update(rules or {})
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[VirtualAccount.__table__, VirtualTrade.__table__])
    factory = sessionmaker(bind=engine)
    by_index = {i: (sig, spot) for i, sig, spot in checks}
    try:
        for i in range(21, len(candles)):
            prev = candles[i - 1]
            o = candles[i - 2][4]
            path = (o, prev[3], prev[2], prev[4]) if prev[4] >= o else (o, prev[2], prev[3], prev[4])
            for j, p in enumerate(path):
                virtual.on_price(factory, p, vix, _at(day, prev[0] + 15 * j + 5), rules=R, replay=True)
            if i in by_index:
                sig, spot = by_index[i]
                virtual.on_signal(factory, sig, spot, candles[:i], vix, _at(day, candles[i][0]), rules=R, replay=True)
        last = candles[-1]
        virtual.on_price(factory, last[4], vix, _at(day, last[0] + 50), rules=R, replay=True)
        db = factory()
        try:
            accs = {a.key: a for a in db.query(VirtualAccount).all()}
            trades = db.query(VirtualTrade).order_by(VirtualTrade.id).all()
            out = {"accounts": {}, "m1_trades": []}
            for p in virtual.PROFILES:
                a = accs.get(p["key"])
                mine = [t for t in trades if t.account_key == p["key"]]
                out["accounts"][p["key"]] = {
                    "pnl": round((a.equity if a else p["start"]) - p["start"], 2),
                    "trades": len(mine),
                    "wins": sum(1 for t in mine if (t.pnl_rs or 0) > 0),
                }
            for t in trades:
                if t.account_key == "m1":
                    out["m1_trades"].append({
                        "in": _hhmm(t.entry_ts), "out": _hhmm(t.exit_ts), "direction": t.direction,
                        "name": f"NIFTY {t.strike} {t.opt_type}", "lots": t.lots,
                        "pnl": t.pnl_rs, "reason": t.exit_reason})
            return out
        finally:
            db.close()
    finally:
        engine.dispose()


def _hhmm(ts):
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(IST).strftime("%H:%M")


def report_card(candles, checks, minutes=REPORT_MINUTES):
    """How often NIFTY was on the signal's side `minutes` after each directional signal."""
    by_min = {c[0] // 60: c for c in candles}
    n = right = 0
    pts = 0.0
    counts = {"LONG": 0, "SHORT": 0, "WAIT": 0, "NO_DATA": 0}
    flips, last = 0, None
    for i, sig, spot in checks:
        s = sig.get("signal", "WAIT")
        counts[s if s in counts else "WAIT"] += 1
        if s not in ("LONG", "SHORT"):
            continue
        if last and s != last:
            flips += 1
        last = s
        later = by_min.get(candles[i][0] // 60 + minutes - 1)
        if not later:
            continue
        gain = (later[4] - spot) if s == "LONG" else (spot - later[4])
        n += 1
        right += gain > 0
        pts += gain
    return {"checks": len(checks), "long": counts["LONG"], "short": counts["SHORT"], "wait": counts["WAIT"],
            "flips": flips, "n": n, "right": right, "pct": round(right / n * 100) if n else None,
            "avg_pts": round(pts / n, 1) if n else None, "minutes": minutes}


# ─── The whole lab ──────────────────────────────────────────────────
def run_lab(days, live=LIVE, alt=ALT, progress=None):
    """Replay `days` ([(date, candles, vix)]) with the live and the other rule set."""
    t0 = time.time()
    out_days = []
    both = [v for v in (live, alt) if v]
    totals = {v["key"]: {p["key"]: 0.0 for p in virtual.PROFILES} for v in both}
    for n, (day, candles, vix) in enumerate(days, 1):
        if progress:
            progress(f"{day.isoformat()} ({n}/{len(days)})")
        checks = engine_checks(candles)
        row = {"date": day.isoformat(), "vix": vix,
               "nifty": {"open": round(candles[0][1], 2), "close": round(candles[-1][4], 2),
                         "change": round(candles[-1][4] - candles[0][1], 2),
                         "high": round(max(c[2] for c in candles), 2), "low": round(min(c[3] for c in candles), 2)},
               "report": report_card(candles, checks), "variants": {}}
        for v in both:
            res = virtual_day(day, candles, breakout_checks(day, candles, vix=vix) if _uses_breakout(v["rules"]) else checks, vix, v["rules"])
            row["variants"][v["key"]] = res
            for k, a in res["accounts"].items():
                totals[v["key"]][k] = round(totals[v["key"]][k] + a["pnl"], 2)
        out_days.append(row)
    return {
        "version": 1,
        "created_at": config.get_ist_now().isoformat(timespec="seconds"),
        "phase": PHASE,
        "variants": [{k: v[k] for k in ("key", "role", "label", "rules", "about")} for v in both],
        "days": out_days,
        "totals": totals,
        "verdict": verdict(out_days, totals, live, alt) if alt else None,
        "elapsed_s": round(time.time() - t0, 1),
        "notes": {
            "hi": "हर दिन नए बैलेंस से · ऑप्शन भाव अनुमानित (Black-Scholes + उस दिन का VIX) · वही कोड जो सर्वर पर लाइव चलता है · सलाह नहीं, परख",
            "en": "Each day starts from fresh balances · option prices estimated (Black-Scholes + that day's VIX) · the same code the server runs live · a test, not advice"},
    }


def verdict(days, totals, live=LIVE, alt=ALT):
    """Did the other rule set do better than the live one? Better in total over all five
    accounts, the smallest (₹10K) account not worse, and — on the days where the two differ
    for the ₹10K account — worse on no more days than better."""
    lk, ak = live["key"], alt["key"]
    better = worse = 0
    for d in days:
        a, b = d["variants"][lk]["accounts"]["m1"]["pnl"], d["variants"][ak]["accounts"]["m1"]["pnl"]
        better += b > a + 1
        worse += b < a - 1
    m1_l, m1_a = totals[lk]["m1"], totals[ak]["m1"]
    m10_l, m10_a = totals[lk]["m10"], totals[ak]["m10"]
    all_l, all_a = sum(totals[lk].values()), sum(totals[ak].values())
    ok = bool(days) and all_a > all_l + 1 and m1_a >= m1_l - 1 and worse <= better
    nd = len(days)
    fmt = lambda x: ("+" if x > 0 else "−" if x < 0 else "") + f"₹{abs(x):,.0f}"
    if alt.get("role") == "previous":
        hi = (f"{'⚠️ पिछले नियम' if ok else '✅ अभी के नियम'} {nd} दिनों में बेहतर रहे — "
              f"₹10K: अभी {fmt(m1_l)} बनाम पिछले {fmt(m1_a)} · ₹4L: अभी {fmt(m10_l)} बनाम पिछले {fmt(m10_a)}")
        en = (f"{'⚠️ The previous rules' if ok else '✅ The live rules'} did better over {nd} days — "
              f"₹10K: live {fmt(m1_l)} vs previous {fmt(m1_a)} · ₹4L: live {fmt(m10_l)} vs previous {fmt(m10_a)}")
    else:
        hi = (f"{'✅ नए नियम पास' if ok else '❌ नए नियम पास नहीं'} ({nd} दिन) — "
              f"₹10K: अभी {fmt(m1_l)} बनाम नए {fmt(m1_a)} · ₹4L: अभी {fmt(m10_l)} बनाम नए {fmt(m10_a)} · "
              f"₹10K में नए नियम {better} दिन बेहतर, {worse} दिन ख़राब")
        en = (f"{'✅ Candidate rules pass' if ok else '❌ Candidate rules do not pass'} ({nd} days) — "
              f"₹10K: live {fmt(m1_l)} vs candidate {fmt(m1_a)} · ₹4L: live {fmt(m10_l)} vs candidate {fmt(m10_a)} · "
              f"₹10K: candidate better on {better} days, worse on {worse}")
    return {"pass": ok, "better_days": better, "worse_days": worse, "hi": hi, "en": en}


# ─── Running it on the server ───────────────────────────────────────
def _quiet(now):
    """True inside market hours on a weekday — the live engine needs the CPU then."""
    return now.weekday() < 5 and QUIET_FROM <= now.time() < QUIET_UNTIL


MESSAGES = {
    "started": {"hi": "▶️ परख शुरू — कुछ मिनट लगेंगे।", "en": "▶️ Replay started — it takes a few minutes."},
    "running": {"hi": "⏳ परख पहले से चल रही है।", "en": "⏳ A replay is already running."},
    "market": {"hi": "⛔ बाज़ार-समय (9:00–15:35) में परख नहीं चलती — engine को पूरा CPU चाहिए।",
               "en": "⛔ No replay during market hours (9:00–15:35) — the live engine needs the CPU."},
    "recent": {"hi": "⏸️ अभी-अभी परख चली थी — 15 मिनट बाद फिर चलाएँ।",
               "en": "⏸️ A replay ran just now — try again in 15 minutes."},
}


def start(db_session_factory, trigger="manual", scheduled=False):
    """Start a lab run in its own thread. Returns (started, reason)."""
    now = config.get_ist_now()
    with _state_lock:
        if _state["running"]:
            return False, "running"
        if _quiet(now):
            return False, "market"
        if not scheduled and trigger in ("manual", "deep", "research") and time.time() - _state["started_ts"] < MIN_GAP_S:
            return False, "recent"
        _state.update(running=True, trigger=trigger, started_at=now.isoformat(timespec="seconds"),
                      started_ts=time.time(), step="data", error=None)
    threading.Thread(target=_run, args=(db_session_factory, trigger), daemon=True, name="replay_lab").start()
    return True, "started"


def _run(db_session_factory, trigger):
    try:
        deep = "research" if trigger == "research" else trigger == "deep"
        if deep == "research":
            import research
            days = []
            payload = research.run(progress=lambda s: _state.update(step=s))
            days_needed = False
        else:
            days_needed = True
        days = days if not days_needed else fetch_month() if deep else fetch_days()
        if days_needed:
            load_contexts()
        if days_needed and len(days) < (DEEP_MIN_DAYS if deep else 1):
            raise RuntimeError(f"only {len(days)} full NIFTY sessions in Yahoo's 1-minute data")
        if days_needed:
            payload = (run_deep if deep else run_lab)(days, progress=lambda s: _state.update(step=s))
        payload["trigger"] = trigger
        db = db_session_factory()
        try:
            db.add(LabRun(payload=json.dumps(payload, ensure_ascii=False, default=str)))
            db.commit()
            old = _runs(db, deep).order_by(LabRun.id.desc()).offset(KEEP_RUNS).all()
            for r in old:
                db.delete(r)
            db.commit()
        finally:
            db.close()
        logger.info(f"Lab ({trigger}): {len(days)} days replayed in {payload['elapsed_s']} s")
    except Exception as e:
        logger.error(f"Lab: run failed: {e}")
        _state.update(error=str(e)[:200])
    finally:
        _state.update(running=False, step=None, finished_at=config.get_ist_now().isoformat(timespec="seconds"))


def maybe_run_daily(db_session_factory):
    """Called every indicator cycle: once a weekday after 15:55 IST, unless a run from
    after today's close is already stored (the server may have restarted)."""
    global _last_auto_day, _last_search_day
    if not db_session_factory:
        return
    now = config.get_ist_now()
    # Friday after 16:03: search two years of data again for a better signal (about 15 s).
    # It only reports; no rule goes live by itself.
    if now.weekday() == 4 and _last_search_day != now.date() and (now.hour, now.minute) >= (16, 3) and not _state["running"]:
        _last_search_day = now.date()
        start(db_session_factory, "research", scheduled=True)
        return
    if now.weekday() >= 5 or _last_auto_day == now.date() or (now.hour, now.minute) < AUTO_AFTER:
        return
    _last_auto_day = now.date()
    db = db_session_factory()
    try:
        row = _runs(db).order_by(LabRun.id.desc()).first()
        if row and row.created_at:
            ts = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=dt.timezone.utc)
            ts = ts.astimezone(IST)
            if ts.date() == now.date() and ts.time() >= QUIET_UNTIL:
                return
    except Exception as e:
        db.rollback()
        logger.error(f"Lab: daily check error: {e}")
    finally:
        db.close()
    start(db_session_factory, "auto")


# ─── Deep replay: a month, continuous, several candidates ───────────
DEEP_VARIANTS = [     # the first one is the live rule; add candidates after it
    {"key": "live", "rules": {}, "label": {"hi": "अभी के नियम", "en": "Live rules"}},
]
DEEP_MIN_DAYS = 10


def fetch_month(now=None, symbol="nifty"):
    """Like fetch_days, for the ~29 days Yahoo keeps in 1-minute data (at most 7 days a request)."""
    now = now or config.get_ist_now()
    tk = yf.Ticker(config.SYMBOLS[symbol])
    by_day = {}
    start = now.date() - dt.timedelta(days=28)
    while start <= now.date():
        end = min(start + dt.timedelta(days=7), now.date() + dt.timedelta(days=1))
        hist = tk.history(start=start.isoformat(), end=end.isoformat(), interval="1m")
        for idx, row in hist.iterrows():
            t = idx.tz_convert(IST)
            sec = t.hour * 3600 + t.minute * 60
            c = (sec, float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]))
            if OPEN_SEC <= sec <= CLOSE_SEC and all(x == x and x > 0 for x in c[1:]):
                by_day.setdefault(t.date(), {})[sec] = c
        start = end
    vix = {}
    for idx, row in yf.Ticker(config.SYMBOLS.get("vix", "^INDIAVIX")).history(period="3mo", interval="1d").iterrows():
        vix[idx.date()] = round(float(row["Open"]), 2)
    out = []
    for d in sorted(by_day):
        if d == now.date() and now.time() < dt.time(15, 31):
            continue
        cs = [by_day[d][s] for s in sorted(by_day[d])]
        if len(cs) >= 300:
            out.append((d, cs, vix.get(d)))
    return out


def continuous_run(days, checks_by_day, rules):
    """All days in one go: balances, and trades the rules let stay open, go on to the next day.
    Returns {"accounts": {key: {...}}, "daily": {key: [closed balance after each day]}}."""
    R = dict(virtual.RULES)
    R.update(rules or {})
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[VirtualAccount.__table__, VirtualTrade.__table__])
    factory = sessionmaker(bind=engine)

    def open_count():
        s = factory()
        try:
            return s.query(VirtualTrade).filter(VirtualTrade.status == "OPEN").count()
        finally:
            s.close()

    daily = {p["key"]: [] for p in virtual.PROFILES}
    try:
        n_open = 0
        for n, (day, candles, vix) in enumerate(days):
            RD = dict(R, carry=False) if n == len(days) - 1 else R     # close everything at the end
            by_index = {i: (sig, spot) for i, sig, spot in checks_by_day[n]}
            if n_open:                                                 # the overnight gap: first price of the day
                virtual.on_price(factory, candles[0][1], vix, _at(day, candles[0][0] + 5), rules=RD, replay=True)
                n_open = open_count()
            for i in range(1, len(candles)):
                if n_open:
                    prev = candles[i - 1]
                    o = candles[i - 2][4] if i >= 2 else prev[1]
                    path = (o, prev[3], prev[2], prev[4]) if prev[4] >= o else (o, prev[2], prev[3], prev[4])
                    for j, p in enumerate(path):
                        virtual.on_price(factory, p, vix, _at(day, prev[0] + 15 * j + 5), rules=RD, replay=True)
                    n_open = open_count()
                if i in by_index:
                    sig, spot = by_index[i]
                    virtual.on_signal(factory, sig, spot, candles[:i], vix, _at(day, candles[i][0]), rules=RD, replay=True)
                    n_open = open_count()
            if n_open:
                last = candles[-1]
                virtual.on_price(factory, last[4], vix, _at(day, last[0] + 50), rules=RD, replay=True)
                n_open = open_count()
            db = factory()
            try:
                accs = {a.key: a.equity for a in db.query(VirtualAccount).all()}
            finally:
                db.close()
            for p in virtual.PROFILES:
                daily[p["key"]].append(round(accs.get(p["key"], p["start"]), 2))
        db = factory()
        try:
            out = {}
            for a in db.query(VirtualAccount).all():
                ts = db.query(VirtualTrade).filter(VirtualTrade.account_key == a.key).all()
                held = [t for t in ts if t.exit_ts and virtual._ist_day(t.exit_ts) != virtual._ist_day(t.entry_ts)]
                out[a.key] = {"pnl": round(a.equity - a.start_capital, 2), "trades": len(ts),
                              "wins": sum(1 for t in ts if (t.pnl_rs or 0) > 0),
                              "best": max([t.pnl_rs or 0 for t in ts], default=0), "max_dd_pct": a.max_drawdown_pct,
                              "held": len(held), "held_pnl": round(sum(t.pnl_rs or 0 for t in held), 2),
                              "held_worst": min([t.pnl_rs or 0 for t in held], default=0)}
            return {"accounts": out, "daily": daily}
        finally:
            db.close()
    finally:
        engine.dispose()


def _weekly(days, balances, start):
    """P&L per expiry week — a carried trade never crosses its expiry, so weeks compare cleanly."""
    out, prev = {}, start
    for (d, _, _), b in zip(days, balances):
        wk = d + dt.timedelta(days=(virtual.RULES["expiry_weekday"] - d.weekday()) % 7)
        out[wk.isoformat()] = round(out.get(wk.isoformat(), 0) + b - prev, 2)
        prev = b
    return out


def deep_verdict(results, days, key):
    """Fixed before the first run. A candidate passes only if, against the live rules,
    1) the five accounts together (each in % of its start) do better in all three timings,
    2) no account does worse by more than 1% of its start on average, and
    3) it is still not worse with its single best week taken out."""
    nph = len(results)
    diffs, acc_diff, weeks = [], {p["key"]: 0.0 for p in virtual.PROFILES}, {}
    for res in results:
        tot = 0.0
        for p in virtual.PROFILES:
            k, s = p["key"], p["start"]
            d = (res[key]["accounts"][k]["pnl"] - res["live"]["accounts"][k]["pnl"]) / s * 100
            tot += d
            acc_diff[k] += d / nph
            a, b = _weekly(days, res[key]["daily"][k], s), _weekly(days, res["live"]["daily"][k], s)
            for w in a:
                weeks[w] = weeks.get(w, 0) + (a[w] - b[w]) / s * 100 / nph
        diffs.append(round(tot, 2))
    rest = sum(weeks.values()) - max(weeks.values())
    c1, c2, c3 = all(x > 0 for x in diffs), all(v >= -1 for v in acc_diff.values()), rest >= 0
    return {"pass": c1 and c2 and c3, "better_every_timing": c1, "no_account_worse": c2, "without_best_week": c3,
            "diff_pct_by_timing": diffs, "diff_pct_by_account": {k: round(v, 2) for k, v in acc_diff.items()},
            "diff_pct_by_week": {w: round(v, 2) for w, v in weeks.items()}, "diff_pct_without_best_week": round(rest, 2)}


def run_deep(days, progress=None):
    t0 = time.time()
    results, cards = [], []
    for ph in range(3):
        checks = []
        for n, (d, candles, _) in enumerate(days, 1):
            if progress:
                progress(f"deep {ph + 1}/3 · engine {n}/{len(days)}")
            checks.append(engine_checks(candles, ph))
        rc = [report_card(c, ch) for (_, c, _), ch in zip(days, checks)]
        n_all, right = sum(r["n"] for r in rc), sum(r["right"] for r in rc)
        cards.append({"n": n_all, "right": right, "pct": round(right / n_all * 100) if n_all else None,
                      "avg_pts": round(sum((r["avg_pts"] or 0) * r["n"] for r in rc) / n_all, 2) if n_all else None})
        res = {}
        for v in DEEP_VARIANTS:
            if progress:
                progress(f"deep {ph + 1}/3 · {v['key']}")
            use = [breakout_checks(d, c, ph, vx) for d, c, vx in days] if _uses_breakout(v["rules"]) else checks
            res[v["key"]] = continuous_run(days, use, v["rules"])
        results.append(res)
    gaps = [abs(b[1][0][1] - a[1][-1][4]) for a, b in zip(days, days[1:])]
    avg = {}
    for v in DEEP_VARIANTS:
        avg[v["key"]] = {p["key"]: {f: round(sum(r[v["key"]]["accounts"][p["key"]][f] for r in results) / 3, 2)
                                    for f in ("pnl", "trades", "wins", "held", "held_pnl", "max_dd_pct")}
                         for p in virtual.PROFILES}
    return {"version": 1, "kind": "deep", "created_at": config.get_ist_now().isoformat(timespec="seconds"),
            "from": days[0][0].isoformat(), "to": days[-1][0].isoformat(), "n_days": len(days),
            "variants": DEEP_VARIANTS, "report": cards, "average": avg,
            "by_timing": [{k: r[k]["accounts"] for k in r} for r in results],
            "verdicts": {v["key"]: deep_verdict(results, days, v["key"]) for v in DEEP_VARIANTS[1:]},
            "overnight_gap_pts": {"avg": round(sum(gaps) / len(gaps), 1), "max": round(max(gaps), 1)} if gaps else None,
            "elapsed_s": round(time.time() - t0, 1)}


def latest_deep(db, kind=True):
    """Newest stored deep replay (GET /api/lab/deep) or signal research (GET /api/lab/research)."""
    status = {k: _state[k] for k in ("running", "trigger", "started_at", "step", "error", "finished_at")}
    row = _runs(db, deep=kind).order_by(LabRun.id.desc()).first()
    return {"status": status, "result": json.loads(row.payload) if row else None}


def _runs(db, deep=False):
    """Stored lab runs of one kind (deep replays share the table with the daily ones)."""
    mark = LabRun.payload.like('%"kind": "deep"%')
    other = LabRun.payload.like('%"kind": "research"%')
    return db.query(LabRun).filter(other if deep == "research" else mark if deep else ~mark & ~other)


def _search_summary(db):
    """The weekly search for a better signal, in numbers for the page."""
    row = _runs(db, "research").order_by(LabRun.id.desc()).first()
    if not row:
        return None
    r = json.loads(row.payload)
    h, f = r.get("hourly") or {}, r.get("five_min") or {}
    return {"date": r["created_at"][:10], "days": h.get("days"), "tried": (h.get("tried") or 0) + (f.get("tried") or 0),
            "passed": [c["idea"] for c in (h.get("passed") or []) + (f.get("passed") or [])]}


def latest(db):
    """Newest stored lab result plus what the lab is doing now."""
    status = {k: _state[k] for k in ("running", "trigger", "started_at", "step", "error", "finished_at")}
    status["can_run"] = not _quiet(config.get_ist_now())
    row = _runs(db).order_by(LabRun.id.desc()).first()
    result = None
    if row:
        try:
            result = json.loads(row.payload)
        except Exception:
            result = None
    return {"status": status, "result": result,
            "candidate": {k: ALT[k] for k in ("key", "role", "label", "rules", "about")} if ALT else None,
            "search": _search_summary(db)}
