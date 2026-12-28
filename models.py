"""
GOAT PRO — Database Models
Trade        : paper trades (unchanged)
SignalLog    : one row per engine signal check during market hours (for the Daily Brief)
DailyBrief   : the saved end-of-day brief, one row per IST trading day
VirtualAccount / VirtualTrade : virtual-money paper accounts that follow the
               five sizes of account (see virtual.py)
LabRun       : results of the replay lab (see replay.py)
"""

from sqlalchemy import Boolean, Column, Integer, Float, String, DateTime, Date, Text, UniqueConstraint
from sqlalchemy.sql import func
from database import Base


class Trade(Base):
    __tablename__ = "trades"

    id = Column(Integer, primary_key=True, index=True)
    direction = Column(String(10), nullable=False)  # LONG or SHORT
    entry_price = Column(Float, nullable=False)
    exit_price = Column(Float, nullable=True)
    pnl = Column(Float, nullable=True)
    status = Column(String(10), default="OPEN")  # OPEN or CLOSED
    signal_type = Column(String(10), default="WAIT")  # LONG, SHORT, WAIT
    trade_date = Column(DateTime(timezone=True), server_default=func.now())


class SignalLog(Base):
    __tablename__ = "signal_logs"

    id = Column(Integer, primary_key=True, index=True)
    ts = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    signal = Column(String(10), nullable=False)  # LONG, SHORT, WAIT, NO_DATA
    confidence = Column(Integer, default=0)
    spot = Column(Float, nullable=True)
    note = Column(String(200), nullable=True)
    data_source = Column(String(30), nullable=True)


class DailyBrief(Base):
    __tablename__ = "daily_briefs"

    id = Column(Integer, primary_key=True, index=True)
    brief_date = Column(Date, nullable=False, unique=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    payload = Column(Text, nullable=False)  # the brief as JSON text


class VirtualAccount(Base):
    """One virtual-money account per stage of the five virtual accounts. Money is not real."""
    __tablename__ = "virtual_accounts_v3"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(10), nullable=False, unique=True, index=True)   # m1, m3, m5, m7, m10
    start_capital = Column(Float, nullable=False)
    equity = Column(Float, nullable=False)          # cash balance after closed trades (₹, virtual)
    peak_equity = Column(Float, nullable=False)
    max_drawdown_pct = Column(Float, default=0.0)
    day = Column(Date, nullable=True)               # IST day the counters below belong to
    day_start_equity = Column(Float, nullable=True)
    day_trades = Column(Integer, default=0)
    day_losses = Column(Integer, default=0)
    day_stop = Column(String(20), nullable=True)    # why entries stopped today
    note = Column(String(40), nullable=True)        # last reason a signal was skipped (e.g. not enough cash)
    last_exit = Column(DateTime(timezone=True), nullable=True)  # for the cool-down after each exit
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class VirtualTrade(Base):
    """A virtual NIFTY weekly ATM option buy (CE on LONG, PE on SHORT)."""
    __tablename__ = "virtual_trades_v3"

    id = Column(Integer, primary_key=True, index=True)
    account_key = Column(String(10), nullable=False, index=True)
    direction = Column(String(10), nullable=False)  # LONG or SHORT (engine signal)
    opt_type = Column(String(2), nullable=False)    # CE or PE
    strike = Column(Integer, nullable=False)
    expiry = Column(Date, nullable=False)
    lots = Column(Integer, nullable=False)
    qty = Column(Integer, nullable=False)           # lots x lot size
    iv = Column(Float, nullable=False)              # % used for pricing (India VIX)
    atr = Column(Float, nullable=False)             # NIFTY ATR (5-min) at entry, points
    risk_pts = Column(Float, nullable=False)        # 1R on NIFTY, points
    entry_index = Column(Float, nullable=False)
    entry_premium = Column(Float, nullable=False)
    stop_index = Column(Float, nullable=False)      # moves: breakeven, then ATR trail
    best_index = Column(Float, nullable=False)
    risk_rs = Column(Float, nullable=False)         # planned loss if the first stop is hit
    entry_ts = Column(DateTime(timezone=True), nullable=False, index=True)
    exit_index = Column(Float, nullable=True)
    exit_premium = Column(Float, nullable=True)
    exit_ts = Column(DateTime(timezone=True), nullable=True)
    exit_reason = Column(String(20), nullable=True) # sl / trail / reverse / time / stale
    cost_rs = Column(Float, nullable=True)
    pnl_rs = Column(Float, nullable=True)           # after costs
    status = Column(String(10), default="OPEN", index=True)  # OPEN or CLOSED


class VirtualNote(Base):
    """Why a virtual trade was taken (journal.py): what the engine saw, as JSON text."""
    __tablename__ = "virtual_trade_notes"

    id = Column(Integer, primary_key=True, index=True)
    run = Column(Integer, nullable=False, index=True)       # 1 = virtual_trades_v2, 2 = virtual_trades_v3
    trade_id = Column(Integer, nullable=False, index=True)
    payload = Column(Text, nullable=False)


class IndicatorCheck(Base):
    """One engine check: every indicator's vote, the situation, NIFTY 30 minutes later (scoreboard.py)."""
    __tablename__ = "indicator_checks"

    id = Column(Integer, primary_key=True, index=True)
    ts = Column(DateTime(timezone=True), nullable=False, index=True)
    spot = Column(Float, nullable=False)
    votes = Column(Text, nullable=False)            # {"ema": 1, "rsi": 0, ...}
    situation = Column(Text, nullable=False)        # ["morning", "choppy", ...]
    after30 = Column(Float, nullable=True)          # NIFTY points, 30 minutes later minus now
    rebuilt = Column(Boolean, default=False)        # filled later from past candles


class IndicatorAccount(Base):
    """One virtual account per indicator, trading only that indicator."""
    __tablename__ = "indicator_accounts"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(20), nullable=False, unique=True)
    start_capital = Column(Float, nullable=False)
    equity = Column(Float, nullable=False)
    last_vote = Column(Integer, default=0)


class IndicatorTrade(Base):
    __tablename__ = "indicator_trades"

    id = Column(Integer, primary_key=True, index=True)
    account_key = Column(String(20), nullable=False, index=True)
    direction = Column(String(10), nullable=False)
    opt_type = Column(String(2), nullable=False)
    strike = Column(Integer, nullable=False)
    expiry = Column(Date, nullable=False)
    qty = Column(Integer, nullable=False)
    iv = Column(Float, nullable=False)
    risk_pts = Column(Float, nullable=False)
    entry_index = Column(Float, nullable=False)
    entry_premium = Column(Float, nullable=False)
    stop_index = Column(Float, nullable=False)
    best_index = Column(Float, nullable=False)
    entry_ts = Column(DateTime(timezone=True), nullable=False)
    situation = Column(Text, nullable=True)
    votes = Column(Text, nullable=True)
    exit_index = Column(Float, nullable=True)
    exit_premium = Column(Float, nullable=True)
    exit_ts = Column(DateTime(timezone=True), nullable=True)
    exit_reason = Column(String(20), nullable=True)
    cause = Column(String(20), nullable=True)       # win / wrong / gave_back / decay
    pnl_rs = Column(Float, nullable=True)
    status = Column(String(10), default="OPEN", index=True)


class Refill(Base):
    """रिफिल रजिस्टर: money added to a virtual account, and what had failed before it."""
    __tablename__ = "virtual_refills"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String(10), nullable=False)       # plan (five accounts) or indicator
    account_key = Column(String(20), nullable=False, index=True)
    ts = Column(DateTime(timezone=True), nullable=False)
    before = Column(Float, nullable=False)
    amount = Column(Float, nullable=False)
    payload = Column(Text, nullable=False)


class LabRun(Base):
    """One run of the replay lab (replay.py): the last few days replayed with the live
    rules and a candidate rule set. The result is kept as JSON text."""
    __tablename__ = "lab_runs"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    payload = Column(Text, nullable=False)


class SpecialEvent(Base):
    """Special trades carried over a long holiday (weekend.py): one row per event, kept as JSON text."""
    __tablename__ = "special_events"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(20), nullable=False, unique=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    status = Column(String(10), nullable=False)     # OPEN / CLOSED / DONE
    payload = Column(Text, nullable=False)


class MarketTrade(Base):
    """The rule on fifteen markets (markets.py): one finished trade of one session, real prices."""
    __tablename__ = "market_trades"
    __table_args__ = (UniqueConstraint("market", "day", name="uq_market_trades_market_day"),)

    id = Column(Integer, primary_key=True, index=True)
    market = Column(String(20), nullable=False, index=True)
    day = Column(Date, nullable=False)
    live = Column(Boolean, nullable=False, index=True)      # False = worked out from past prices
    side = Column(Integer, nullable=False)                  # 1 up, -1 down
    hour = Column(Integer, nullable=False)                  # hours after the open
    entry = Column(Float, nullable=False)
    stop = Column(Float, nullable=False)
    exit = Column(Float, nullable=False)
    why = Column(String(10), nullable=False)                # stop / end
    risk_pct = Column(Float, nullable=False)
    gross_pct = Column(Float, nullable=False)
    net_pct = Column(Float, nullable=False)


class FilterChange(Base):
    """फ़िल्टर रजिस्टर: a situation paused or reopened for an indicator (filters.py), with the evidence."""
    __tablename__ = "filter_changes"

    id = Column(Integer, primary_key=True, index=True)
    ts = Column(DateTime(timezone=True), nullable=False)
    kind = Column(String(10), nullable=False)       # indicator / plan
    indicator = Column(String(20), nullable=False)
    situation = Column(String(30), nullable=False)
    action = Column(String(10), nullable=False)     # pause / open
    payload = Column(Text, nullable=False)
