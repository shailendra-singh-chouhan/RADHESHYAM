"""
API Routes — Dashboard, Data, Trades, Execute, Close
"""

import os
from fastapi import APIRouter, Request, Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from database import get_db
from models import Trade
from strategy import shared_state
import trading
import brief
import config
import journal
import replay
import scoreboard
import virtual
from database import SessionLocal
from datetime import date
from fastapi import HTTPException
from config import AUTO_TRADE_ENABLED, MAX_DAILY_LOSS, get_ist_now

router = APIRouter()

DASHBOARD_FILE = os.path.join(os.path.dirname(__file__), "dashboard.html")


class ExecuteTradeRequest(BaseModel):
    signal: str = "WAIT"


def load_dashboard_html():
    try:
        with open(DASHBOARD_FILE, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return "<h1>dashboard.html not found</h1>"


@router.get("/", response_class=HTMLResponse)
def serve_dashboard():
    return load_dashboard_html()


# When this server process started (IST) — changes on every deploy or restart.
_STARTED = get_ist_now().isoformat(timespec="seconds")


@router.api_route("/health", methods=["GET", "HEAD"])
def health():
    import database
    body = {"status": "ok", "db": database.DB_MODE,
            "commit": os.getenv("RENDER_GIT_COMMIT", "")[:7] or "local",
            "started": _STARTED}
    if database.DB_NOTE:
        body["db_note"] = database.DB_NOTE
    return body


@router.api_route("/api/data", methods=["GET", "HEAD"])
def get_dashboard_data(request: Request, db: Session = Depends(get_db)):
    data = dict(shared_state)

    spot = data.get("spot", 0)
    data.pop("candles", None)                 # served by /api/candles
    data["phase"] = config.market_phase()

    # Active trade PnL — direction aware
    active = data.get("active_trade")
    if active and active.get("direction") and spot > 0:
        entry = active.get("entry", 0)
        direction = active["direction"]
        if direction == "SHORT":
            active["live_pnl"] = round(entry - spot, 2)
        else:
            active["live_pnl"] = round(spot - entry, 2)

    # Source labels
    greeks = data.get("greeks", {})
    if greeks and "source" not in greeks:
        greeks["source"] = "UNAVAILABLE"
    data["greeks"] = greeks

    oi = data.get("oi_data", {})
    if oi and "source" not in oi:
        oi["source"] = "UNAVAILABLE"
    data["oi_data"] = oi

    gl = data.get("global", {})
    if gl and "source" not in gl:
        gl["source"] = "YAHOO_FINANCE"
    data["global"] = gl

    inst = data.get("institutional_stats", {})
    if inst and "status" not in inst:
        inst["status"] = "UNAVAILABLE"
    data["institutional_stats"] = inst

    # Auto-trade status
    data["auto_trade"] = {
        "action": "enabled" if AUTO_TRADE_ENABLED else "disabled",
        "reason": (
            "Auto-trade active"
            if AUTO_TRADE_ENABLED
            else "Auto-trade is off (safety default) — set config.AUTO_TRADE_ENABLED=True to turn on"
        ),
    }

    # Session PnL (TODAY only, in rupees) + win rate — one source of truth
    session_pnl = trading.get_today_pnl_rs(db)
    data["session_pnl_rs"] = session_pnl
    stats = trading.get_institutional_stats(db)
    data["win_rate"] = stats["win_rate"]
    data["total_trades"] = stats["total_trades"]

    # Risk check (same limit as trading.py)
    if session_pnl <= -MAX_DAILY_LOSS:
        data["risk_ok"] = False
        data["risk_message"] = f"Risk limit hit! Day PnL: ₹{session_pnl:.2f}"
    else:
        data["risk_ok"] = True
        data["risk_message"] = f"Risk OK (Day PnL: ₹{session_pnl:.2f})"

    return data


@router.get("/api/candles")
def candles(minutes: int = 5):
    """Today's (or the last session's) NIFTY candles for the chart, built from 1-minute data."""
    m, out = max(1, min(minutes, 60)), {}
    for sec, o, h, l, c in shared_state.get("candles") or []:
        b = sec // (m * 60)
        if b in out:
            x = out[b]
            x["high"], x["low"], x["close"] = max(x["high"], h), min(x["low"], l), c
        else:
            out[b] = {"time": b * m * 60, "open": o, "high": h, "low": l, "close": c}
    return {"minutes": m, "candles": [out[k] for k in sorted(out)]}


@router.get("/api/trades")
def get_trades(db: Session = Depends(get_db)):
    trades = db.query(Trade).order_by(Trade.id.desc()).limit(50).all()
    result = []
    for t in trades:
        result.append({
            "id": t.id,
            "direction": t.direction,
            "entry": t.entry_price,
            "exit": t.exit_price,
            "pnl": t.pnl,
            "status": t.status,
            "signal": t.signal_type,
            "timestamp": t.trade_date.isoformat() if t.trade_date else None,
        })
    return {"trades": result}


@router.post("/api/execute_trade")
def execute_trade(body: ExecuteTradeRequest, db: Session = Depends(get_db)):
    signal = body.signal

    spot = shared_state.get("spot", 0)
    if not spot:
        return {"error": "No spot price available"}

    trade = trading.open_paper_trade(db, signal, spot)
    if trade:
        return {"status": "ok", "trade_id": trade.id, "direction": trade.direction, "entry": trade.entry_price}
    return {"error": "Cannot open trade — check risk limits or existing active trade"}


@router.post("/api/close_trade")
def close_trade(request: Request, db: Session = Depends(get_db)):
    spot = shared_state.get("spot", 0)
    if not spot:
        return {"error": "No spot price available"}

    trade = trading.close_paper_trade(db, spot)
    if trade:
        return {"status": "ok", "pnl": trade.pnl, "exit": trade.exit_price}
    return {"error": "No active trade to close"}


# ─── Daily Brief ────────────────────────────────────────────────────
def _parse_day(day: str) -> date:
    try:
        return date.fromisoformat(day)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")


@router.get("/api/brief/today")
def brief_today(db: Session = Depends(get_db)):
    """Today's brief: the saved one after 15:40 IST, else a live preview (not saved)."""
    return brief.get_brief(db, get_ist_now().date())


@router.get("/api/briefs")
def brief_list(limit: int = 30, db: Session = Depends(get_db)):
    """Saved briefs, newest first, with their headline numbers."""
    return {"briefs": brief.list_briefs(db, limit)}


@router.get("/api/brief/{day}")
def brief_for_day(day: str, db: Session = Depends(get_db)):
    """The brief for one IST day (YYYY-MM-DD): saved if there is one, else built now (not saved)."""
    d = _parse_day(day)
    if d > get_ist_now().date():
        raise HTTPException(status_code=400, detail="date is in the future")
    return brief.get_brief(db, d)


@router.post("/api/brief/rebuild")
def brief_rebuild(day: str = None, db: Session = Depends(get_db)):
    """Build and save the brief for a day (default: today) — e.g. after fixing a trade."""
    d = _parse_day(day) if day else get_ist_now().date()
    if d > get_ist_now().date():
        raise HTTPException(status_code=400, detail="date is in the future")
    return brief.save_brief(db, d, brief.build_brief(db, d))


# ─── Virtual accounts (1000% plan) ───────────────────────────────────
@router.get("/api/virtual")
def virtual_accounts(db: Session = Depends(get_db)):
    """Virtual-money paper accounts, one per stage of the 1000% plan (read-only)."""
    return virtual.summary(db, shared_state.get("spot", 0) or 0, shared_state.get("vix"))


# ─── Replay lab (परख-प्रयोगशाला) ──────────────────────────────────────
@router.get("/api/lab")
def lab_latest(db: Session = Depends(get_db)):
    """Newest replay-lab result (last 5 days, live vs candidate rules) and the lab's status."""
    return replay.latest(db)


@router.post("/api/lab/run")
def lab_run():
    """Start a replay now — only outside market hours, one at a time, at most every 15 min."""
    started, reason = replay.start(SessionLocal, "manual")
    return {"started": started, "reason": reason, "message": replay.MESSAGES.get(reason)}


@router.get("/api/lab/deep")
def lab_deep(db: Session = Depends(get_db)):
    """Newest deep replay: about a month, continuous, several candidate rules."""
    return replay.latest_deep(db)


@router.post("/api/lab/deep/run")
def lab_deep_run():
    """Start a deep replay — outside market hours, one at a time (takes many minutes)."""
    started, reason = replay.start(SessionLocal, "deep")
    return {"started": started, "reason": reason, "message": replay.MESSAGES.get(reason)}


@router.get("/api/lab/research")
def lab_research(db: Session = Depends(get_db)):
    """Newest signal research (research.py): two years of hourly and 60 days of 5-minute bars."""
    return replay.latest_deep(db, "research")


@router.post("/api/lab/research/run")
def lab_research_run():
    """Start the signal research — outside market hours."""
    started, reason = replay.start(SessionLocal, "research")
    return {"started": started, "reason": reason, "message": replay.MESSAGES.get(reason)}


@router.get("/api/virtual/journal")
def virtual_journal(limit: int = 60, db: Session = Depends(get_db)):
    """Every virtual decision: why it was taken, why it ended, the result in each account."""
    return journal.read(db, max(1, min(limit, 500)))


@router.get("/api/indicators")
def indicator_scoreboard(db: Session = Depends(get_db)):
    """Which indicator works in which situation, the indicator accounts and the refill register."""
    return scoreboard.read(db)
