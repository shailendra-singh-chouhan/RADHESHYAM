"""
GOAT PRO — सौदों की डायरी (trade journal)

For every virtual trade: what the engine saw when it entered (each of its 6 checks, the
indicator values, the confidence), and why the trade ended. The note is written in the same
moment as the trade. For trades made before 23 Dec 2026 it is rebuilt once from that day's
1-minute candles, together with the engine's own words from the signal log, and marked "rebuilt".

Nothing here is ever deleted, and no balance is ever reset by a rule change: accounts and
trades go on, and each note says which rule set (virtual.MODEL) took the trade.
"""

import datetime as dt
import json
import logging
import threading
import time

import yfinance as yf
from sqlalchemy import text

import config
from config import IST
from models import SignalLog, VirtualNote, VirtualTrade

logger = logging.getLogger(__name__)

CHECKS = {
    "hour_break_up": ("पहले घंटे (9:15–10:15) की रेंज ऊपर टूटी", "first-hour range (9:15–10:15) broken upwards"),
    "hour_break_down": ("पहले घंटे (9:15–10:15) की रेंज नीचे टूटी", "first-hour range (9:15–10:15) broken downwards"),
    "daily_trend_up": ("बड़ा रुझान ऊपर (पिछला बंद भाव 20 दिन के औसत से ऊपर)", "daily trend up (previous close above its 20-day average)"),
    "daily_trend_down": ("बड़ा रुझान नीचे (पिछला बंद भाव 20 दिन के औसत से नीचे)", "daily trend down (previous close below its 20-day average)"),
    "orb_breakdown": ("सुबह 9:15–9:30 की रेंज नीचे टूटी", "opening range broken downwards"),
    "orb_breakout": ("सुबह 9:15–9:30 की रेंज ऊपर टूटी", "opening range broken upwards"),
    "below_vwap": ("भाव दिन के औसत (VWAP) से नीचे", "price below the day's average (VWAP)"),
    "above_vwap": ("भाव दिन के औसत (VWAP) से ऊपर", "price above the day's average (VWAP)"),
    "ema_bearish": ("छोटा औसत बड़े औसत से नीचे (EMA 9 < 21)", "EMA 9 below EMA 21"),
    "ema_bullish": ("छोटा औसत बड़े औसत से ऊपर (EMA 9 > 21)", "EMA 9 above EMA 21"),
    "rsi_not_oversold": ("RSI गिरावट वाले दायरे में (25–40)", "RSI in the falling zone (25–40)"),
    "rsi_not_overbought": ("RSI तेज़ी वाले दायरे में (60–75)", "RSI in the rising zone (60–75)"),
    "macd_bearish": ("MACD नीचे की ओर", "MACD pointing down"),
    "macd_bullish": ("MACD ऊपर की ओर", "MACD pointing up"),
    "supertrend_sell": ("Supertrend: गिरावट", "Supertrend: SELL"),
    "supertrend_buy": ("Supertrend: तेज़ी", "Supertrend: BUY"),
}


def payload(signal, model, rebuilt=False, engine_note=None):
    return json.dumps({
        "signal": signal.get("signal"), "confidence": int(signal.get("confidence") or 0),
        "checks": {k: bool(v) for k, v in (signal.get("checklist") or {}).items()},
        "values": signal.get("values") or {}, "note": engine_note or signal.get("note") or "",
        "model": model, "rebuilt": rebuilt}, ensure_ascii=False, default=float)


def _aware(ts):
    if isinstance(ts, str):
        ts = dt.datetime.fromisoformat(ts)
    return ts if ts is None or ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)


COLS = ("id, account_key, direction, opt_type, strike, expiry, lots, entry_index, entry_premium, exit_index, "
        "exit_premium, entry_ts, exit_ts, exit_reason, pnl_rs, status, atr, risk_rs")


def _trades(db):
    """All virtual trades ever: [(run, row)], run 1 from the _v2 table, run 2 from _v3."""
    out = []
    for run, table in ((1, "virtual_trades_v2"), (2, VirtualTrade.__tablename__)):
        try:
            out += [(run, r) for r in db.execute(text(f"SELECT {COLS} FROM {table} ORDER BY id")).mappings().all()]
        except Exception:
            db.rollback()
    return out


# ─── Rebuilding the reasons of older trades (once) ──────────────────
def backfill(factory):
    db = factory()
    try:
        have = {(n.run, n.trade_id) for n in db.query(VirtualNote).all()}
        todo = [(run, t) for run, t in _trades(db) if (run, t["id"]) not in have]
        if not todo:
            return 0
        import strategy
        days, done, cache = {}, 0, {}
        for run, t in todo:
            ts = _aware(t["entry_ts"]).astimezone(IST)
            if (config.get_ist_now().date() - ts.date()).days > 27:
                continue                                  # Yahoo keeps ~29 days of 1-minute data
            if ts.date() not in days:
                h = yf.Ticker(config.SYMBOLS["nifty"]).history(
                    start=ts.date().isoformat(), end=(ts.date() + dt.timedelta(days=1)).isoformat(), interval="1m")
                rows = []
                for idx, r in h.iterrows():
                    x = idx.tz_convert(IST)
                    rows.append((x.hour * 3600 + x.minute * 60, float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"])))
                days[ts.date()] = [c for c in rows if all(v == v for v in c)]
            minute = ts.hour * 3600 + ts.minute * 60
            key = (ts.date(), minute, t["direction"])
            if key not in cache:
                cs = [c for c in days[ts.date()] if c[0] < minute]
                if len(cs) < 21:
                    continue
                sig = strategy.compute_real_signal(cs, float(t["entry_index"]), orb=strategy.orb_range(cs),
                                                   publish=False, side=t["direction"])
                logs = db.query(SignalLog).filter(SignalLog.ts >= _aware(t["entry_ts"]) - dt.timedelta(seconds=90),
                                                  SignalLog.ts <= _aware(t["entry_ts"]) + dt.timedelta(seconds=90)).all()
                log = next((s for s in logs if s.signal == t["direction"]), None)
                if log:
                    sig["confidence"] = log.confidence
                cache[key] = (sig, log.note if log else None)
            sig, words = cache[key]
            db.add(VirtualNote(run=run, trade_id=t["id"], payload=payload(sig, f"run {run}", True, words)))
            done += 1
        db.commit()
        logger.info(f"Journal: reasons rebuilt for {done} older trades")
        return done
    except Exception as e:
        db.rollback()
        logger.error(f"Journal: rebuild error: {e}")
        return 0
    finally:
        db.close()


def start_backfill(factory, delay=45):
    def work():
        time.sleep(delay)
        backfill(factory)
    threading.Thread(target=work, daemon=True, name="journal_backfill").start()


# ─── Reading ────────────────────────────────────────────────────────
def read(db, limit=60):
    """Decisions, newest first. The five accounts act on the same signal, so their trades of
    one moment are one decision with five results."""
    import virtual
    notes = {(n.run, n.trade_id): json.loads(n.payload) for n in db.query(VirtualNote).all()}
    groups, order = {}, []
    for run, t in _trades(db):
        ts = _aware(t["entry_ts"]).astimezone(IST)
        key = (run, ts.strftime("%Y-%m-%d %H:%M"), t["direction"], t["strike"])
        if key not in groups:
            groups[key] = {"run": run, "time": key[1], "direction": t["direction"],
                           "name": f"NIFTY {t['strike']} {t['opt_type']}", "entry_index": t["entry_index"],
                           "entry_premium": t["entry_premium"], "atr": t["atr"], "why": None, "results": []}
            order.append(key)
        g = groups[key]
        n = notes.get((run, t["id"]))
        if n and not g["why"]:
            g["why"] = dict(n, checks=[{"key": k, "ok": ok, "hi": CHECKS.get(k, (k, k))[0], "en": CHECKS.get(k, (k, k))[1]}
                                       for k, ok in n["checks"].items()])
        xt = _aware(t["exit_ts"])
        g["results"].append({
            "stage": virtual.PROFILE.get(t["account_key"], {}).get("stage", t["account_key"]), "start": virtual.PROFILE.get(t["account_key"], {}).get("start"),
            "lots": t["lots"], "risk_rs": t["risk_rs"], "pnl_rs": t["pnl_rs"], "status": t["status"], "exit_premium": t["exit_premium"],
            "exit_index": t["exit_index"], "exit_time": xt.astimezone(IST).strftime("%Y-%m-%d %H:%M") if xt else None,
            "reason": virtual.REASONS.get(t["exit_reason"]) if t["exit_reason"] else None})
    order.sort(key=lambda k: k[1], reverse=True)
    return {"decisions": len(order), "journal": [groups[k] for k in order[:limit]]}
