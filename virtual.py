"""
GOAT PRO — Virtual accounts (आभासी खाते) for the "1000% Capital Growth Plan"

Five virtual-money paper accounts, one per stage of the plan shown on the
dashboard. Each follows the GOAT PRO engine's NIFTY signal by itself, with the
plan's Key Rule: never risk more than 1% of the account on one trade, and stop
for the day when the loss limit is hit. The money is NOT real: no broker, no
order, no AUTO_TRADE (that switch stays off and is not used here). This is a
simulation to see, honestly, how the engine and the plan would have done.
Nothing here is advice to buy or sell anything.

Model (kept simple and stated plainly):
  * Instrument: NIFTY 50 index points. 1 unit = ₹1 per point. Units, not lots,
    so small accounts can take part; the page shows what that is in real lots.
  * Entry: a new engine check says LONG or SHORT with confidence >= MIN_SIGNAL_CONFIDENCE,
    09:30–15:00 IST, fresh candles only (no entries on holidays / stale data).
  * Size: units = (1% of balance) ÷ SL points.
  * Exit: SL 30 / target 50 points (same as GOAT PRO's paper trade), an opposite
    signal, or square-off at 15:15. Checked on every price poll (15 s) — on the
    last price, not on candle highs/lows.
  * Cost: ₹40 assumed per round trip (brokerage + charges), taken from P&L.
  * Daily limits: loss limit 2% of the day's opening balance; stage 1 also stops
    for the day once it is up 1% ("Daily 1% compounding"). No cap on the number
    of trades: the engine trades as often as its signals say, inside those limits.
"""

import datetime as dt
import logging
import os
import threading

import config
from config import IST, NIFTY_LOT_SIZE, MIN_SIGNAL_CONFIDENCE
from models import VirtualAccount, VirtualTrade

logger = logging.getLogger(__name__)

ENABLED = os.getenv("VIRTUAL_TRADING", "true").lower() != "false"

RULES = {
    "risk_pct": 1.0,          # Key Rule: kabhi bhi 1% se zyada risk mat lo
    "daily_loss_pct": 2.0,    # loss limit hit ho toh screen band karo
    "sl_points": 30.0,
    "target_points": 50.0,
    "cost_rs": 40.0,
    "min_confidence": MIN_SIGNAL_CONFIDENCE,
    "max_trades_per_day": None,  # no cap — only the 1% risk and 2% daily loss limit apply
    "entry_from": "09:30",
    "entry_until": "15:00",
    "square_off": "15:15",
}

# The stages exactly as the dashboard's 1000% Capital Growth Plan lists them.
PROFILES = [
    {"key": "m1", "stage": "Month 1–2", "start": 10000, "target": 25000, "max_trades": None, "daily_goal_pct": 1.0,
     "plan": {"hi": "रोज़ 1% बढ़त", "en": "Daily 1% compounding"},
     "not_simulated": {"hi": "", "en": ""}},
    {"key": "m3", "stage": "Month 3–4", "start": 25000, "target": 60000, "max_trades": None, "daily_goal_pct": None,
     "plan": {"hi": "पोज़िशन बड़ी · expiry scalping", "en": "Bigger size · expiry scalping"},
     "not_simulated": {"hi": "expiry scalping अभी शामिल नहीं", "en": "expiry scalping not simulated yet"}},
    {"key": "m5", "stage": "Month 5–6", "start": 60000, "target": 150000, "max_trades": None, "daily_goal_pct": None,
     "plan": {"hi": "कई बाज़ार · Smart Money", "en": "Multi-market · Smart Money follow"},
     "not_simulated": {"hi": "कई बाज़ार / Smart Money अभी शामिल नहीं (केवल NIFTY)", "en": "multi-market / Smart Money not simulated (NIFTY only)"}},
    {"key": "m7", "stage": "Month 7–9", "start": 150000, "target": 400000, "max_trades": None, "daily_goal_pct": None,
     "plan": {"hi": "2–3 लॉट · कमोडिटी", "en": "2–3 lots · add commodity"},
     "not_simulated": {"hi": "कमोडिटी अभी शामिल नहीं", "en": "commodity not simulated yet"}},
    {"key": "m10", "stage": "Month 10–12", "start": 400000, "target": 1000000, "max_trades": None, "daily_goal_pct": None,
     "plan": {"hi": "पूरा GOAT मोड", "en": "Full GOAT mode"},
     "not_simulated": {"hi": "", "en": ""}},
]
PROFILE = {p["key"]: p for p in PROFILES}

REASONS = {
    "target": {"hi": "लक्ष्य", "en": "target"},
    "sl": {"hi": "स्टॉप-लॉस", "en": "stop-loss"},
    "reverse": {"hi": "उल्टा संकेत", "en": "opposite signal"},
    "time": {"hi": "3:15 पर बंद", "en": "3:15 square-off"},
    "stale": {"hi": "पिछले दिन का सौदा", "en": "carried from earlier day"},
}
DAY_STOPS = {
    "goal": {"hi": "आज का 1% लक्ष्य पूरा", "en": "today's 1% goal reached"},
    "loss": {"hi": "आज की हानि-सीमा", "en": "daily loss limit hit"},
    "count": {"hi": "आज के सौदे पूरे", "en": "today's trade count used"},
}
DISCLAIMER = {
    "hi": "आभासी पैसा — असली नहीं। GOAT PRO engine के संकेतों पर अपने-आप paper सौदे; शैक्षिक प्रयोग, किसी शेयर को ख़रीदने या बेचने की सलाह नहीं।",
    "en": "Virtual money — not real. Paper trades taken automatically on the GOAT PRO engine's signals; an educational experiment, not advice to buy or sell any security.",
}

_lock = threading.Lock()


def _hm(text):
    h, m = text.split(":")
    return dt.time(int(h), int(m))


ENTRY_FROM, ENTRY_UNTIL, SQUARE_OFF = _hm(RULES["entry_from"]), _hm(RULES["entry_until"]), _hm(RULES["square_off"])


def _utc(ts):
    return ts.astimezone(dt.timezone.utc)


def _ist_day(ts):
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(IST).date()


# ─── Accounts ───────────────────────────────────────────────────────
def ensure_accounts(db):
    """Create any missing stage account with its starting virtual capital."""
    have = {a.key for a in db.query(VirtualAccount).all()}
    added = False
    for p in PROFILES:
        if p["key"] not in have:
            db.add(VirtualAccount(key=p["key"], start_capital=float(p["start"]), equity=float(p["start"]),
                                  peak_equity=float(p["start"]), max_drawdown_pct=0.0, day_trades=0))
            added = True
    if added:
        db.commit()


def _roll_day(acc, today):
    if acc.day != today:
        acc.day = today
        acc.day_start_equity = acc.equity
        acc.day_trades = 0
        acc.day_stop = None


def _close(db, acc, trade, price, now, reason):
    pts = (price - trade.entry_price) if trade.direction == "LONG" else (trade.entry_price - price)
    pnl = round(pts * trade.qty - (trade.cost_rs or 0), 2)
    trade.exit_price = round(price, 2)
    trade.exit_ts = _utc(now)
    trade.exit_reason = reason
    trade.pnl_rs = pnl
    trade.status = "CLOSED"
    acc.equity = round(acc.equity + pnl, 2)
    if acc.equity > acc.peak_equity:
        acc.peak_equity = acc.equity
    dd = (acc.peak_equity - acc.equity) / acc.peak_equity * 100 if acc.peak_equity else 0
    acc.max_drawdown_pct = round(max(acc.max_drawdown_pct or 0, dd), 2)
    # day limits after this result (only for a trade of today)
    if _ist_day(trade.entry_ts) == acc.day and acc.day_start_equity:
        day_pct = (acc.equity - acc.day_start_equity) / acc.day_start_equity * 100
        goal = PROFILE[acc.key]["daily_goal_pct"]
        if day_pct <= -RULES["daily_loss_pct"]:
            acc.day_stop = "loss"
        elif goal is not None and day_pct >= goal:
            acc.day_stop = "goal"


def _open(db, acc, direction, spot, now):
    risk = acc.equity * RULES["risk_pct"] / 100
    qty = int(risk // RULES["sl_points"])
    if qty < 1:
        return None
    sl = spot - RULES["sl_points"] if direction == "LONG" else spot + RULES["sl_points"]
    tgt = spot + RULES["target_points"] if direction == "LONG" else spot - RULES["target_points"]
    t = VirtualTrade(account_key=acc.key, direction=direction, qty=qty, entry_price=round(spot, 2),
                     sl=round(sl, 2), target=round(tgt, 2), entry_ts=_utc(now),
                     cost_rs=RULES["cost_rs"], status="OPEN")
    db.add(t)
    acc.day_trades = (acc.day_trades or 0) + 1
    cap = PROFILE[acc.key]["max_trades"]
    if cap and acc.day_trades >= cap and not acc.day_stop:
        acc.day_stop = "count"
    return t


def _fresh(last_candle_seconds, now):
    """Candles are today's and recent (holidays / stale feed give old ones)."""
    if last_candle_seconds is None:
        return False
    now_s = now.hour * 3600 + now.minute * 60 + now.second
    return now_s - 600 <= last_candle_seconds <= now_s + 120


# ─── Called by the engine ───────────────────────────────────────────
def on_signal(db_session_factory, signal: dict, spot: float, last_candle_seconds=None, now=None):
    """A new engine check (every 3 min): close on opposite signal, open new trades."""
    if not ENABLED or not db_session_factory or not spot or spot <= 0:
        return
    now = now or config.get_ist_now()
    if now.weekday() >= 5:
        return
    sig = str((signal or {}).get("signal", "WAIT"))
    conf = int((signal or {}).get("confidence", 0) or 0)
    strong = sig in ("LONG", "SHORT") and conf >= RULES["min_confidence"]
    with _lock:
        db = db_session_factory()
        try:
            ensure_accounts(db)
            today = now.date()
            opens = {t.account_key: t for t in db.query(VirtualTrade).filter(VirtualTrade.status == "OPEN").all()}
            for acc in db.query(VirtualAccount).all():
                if acc.key not in PROFILE:
                    continue
                _roll_day(acc, today)
                t = opens.get(acc.key)
                if t and strong and t.direction != sig:
                    _close(db, acc, t, spot, now, "reverse")
                    t = None
                if t is not None or not strong:
                    continue
                if not (ENTRY_FROM <= now.time() <= ENTRY_UNTIL) or not _fresh(last_candle_seconds, now):
                    continue
                if acc.day_stop:
                    continue
                _open(db, acc, sig, spot, now)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Virtual: signal step error: {e}")
        finally:
            db.close()


def on_price(db_session_factory, spot: float, now=None):
    """Every price poll (15 s): stop-loss, target, 3:15 square-off, leftovers."""
    if not ENABLED or not db_session_factory or not spot or spot <= 0:
        return
    now = now or config.get_ist_now()
    with _lock:
        db = db_session_factory()
        try:
            opens = db.query(VirtualTrade).filter(VirtualTrade.status == "OPEN").all()
            if not opens:
                return
            accs = {a.key: a for a in db.query(VirtualAccount).all()}
            for t in opens:
                acc = accs.get(t.account_key)
                if acc is None:
                    continue
                if _ist_day(t.entry_ts) != now.date():
                    _close(db, acc, t, spot, now, "stale")
                elif now.time() >= SQUARE_OFF:
                    _close(db, acc, t, spot, now, "time")
                elif t.direction == "LONG" and spot <= t.sl or t.direction == "SHORT" and spot >= t.sl:
                    _close(db, acc, t, spot, now, "sl")
                elif t.direction == "LONG" and spot >= t.target or t.direction == "SHORT" and spot <= t.target:
                    _close(db, acc, t, spot, now, "target")
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Virtual: price step error: {e}")
        finally:
            db.close()


# ─── For the page ───────────────────────────────────────────────────
def summary(db, spot: float = 0, now=None):
    now = now or config.get_ist_now()
    ensure_accounts(db)
    today = now.date()
    accs = {a.key: a for a in db.query(VirtualAccount).all()}
    trades = db.query(VirtualTrade).order_by(VirtualTrade.id.desc()).all()
    out = []
    for p in PROFILES:
        a = accs.get(p["key"])
        if a is None:
            continue
        mine = [t for t in trades if t.account_key == p["key"]]
        closed = [t for t in mine if t.status == "CLOSED"]
        wins = sum(1 for t in closed if (t.pnl_rs or 0) > 0)
        today_closed = [t for t in closed if _ist_day(t.entry_ts) == today]
        open_t = next((t for t in mine if t.status == "OPEN"), None)
        live = None
        if open_t:
            pts = (spot - open_t.entry_price) if open_t.direction == "LONG" else (open_t.entry_price - spot)
            live = {"direction": open_t.direction, "qty": open_t.qty, "entry": open_t.entry_price,
                    "sl": open_t.sl, "target": open_t.target, "lots": round(open_t.qty / NIFTY_LOT_SIZE, 2),
                    "live_pnl_rs": round(pts * open_t.qty - (open_t.cost_rs or 0), 2) if spot else None}
        next_qty = int((a.equity * RULES["risk_pct"] / 100) // RULES["sl_points"])
        span = p["target"] - p["start"]
        stop = a.day_stop if a.day == today else None
        out.append({
            "key": p["key"], "stage": p["stage"], "plan": p["plan"], "not_simulated": p["not_simulated"],
            "start": p["start"], "target": p["target"], "equity": round(a.equity, 2),
            "return_pct": round((a.equity - p["start"]) / p["start"] * 100, 2),
            "progress_pct": round(max(0.0, min(100.0, (a.equity - p["start"]) / span * 100)), 1) if span else 0,
            "trades": len(closed), "wins": wins,
            "win_rate": round(wins / len(closed) * 100, 1) if closed else None,
            "today_pnl_rs": round(sum(t.pnl_rs or 0 for t in today_closed), 2),
            "today_trades": len([t for t in mine if _ist_day(t.entry_ts) == today]),
            "max_trades": p["max_trades"], "max_drawdown_pct": a.max_drawdown_pct or 0,
            "day_stop": stop, "day_stop_text": DAY_STOPS.get(stop) if stop else None,
            "next_qty": next_qty, "next_lots": round(next_qty / NIFTY_LOT_SIZE, 2),
            "open": live,
        })
    recent = []
    for t in trades[:12]:
        recent.append({"key": t.account_key, "stage": PROFILE.get(t.account_key, {}).get("stage", t.account_key),
                       "direction": t.direction, "qty": t.qty, "entry": t.entry_price, "exit": t.exit_price,
                       "status": t.status, "pnl_rs": t.pnl_rs,
                       "reason": REASONS.get(t.exit_reason) if t.exit_reason else None,
                       "entry_time": t.entry_ts.astimezone(IST).strftime("%d %b %H:%M") if t.entry_ts and t.entry_ts.tzinfo
                       else (t.entry_ts.replace(tzinfo=dt.timezone.utc).astimezone(IST).strftime("%d %b %H:%M") if t.entry_ts else None)})
    return {"enabled": ENABLED, "rules": RULES, "lot_size": NIFTY_LOT_SIZE, "accounts": out,
            "recent": recent, "disclaimer": DISCLAIMER, "as_of": now.isoformat(timespec="seconds")}
