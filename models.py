"""
GOAT PRO — Database Models
Trade        : paper trades (unchanged)
SignalLog    : one row per engine signal check during market hours (for the Daily Brief)
DailyBrief   : the saved end-of-day brief, one row per IST trading day
VirtualAccount / VirtualTrade : virtual-money paper accounts that follow the
               "1000% Capital Growth Plan" stages (see virtual.py)
"""

from sqlalchemy import Column, Integer, Float, String, DateTime, Date, Text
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
    """One virtual-money account per stage of the 1000% plan. Money is not real."""
    __tablename__ = "virtual_accounts"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(10), nullable=False, unique=True, index=True)   # m1, m3, m5, m7, m10
    start_capital = Column(Float, nullable=False)
    equity = Column(Float, nullable=False)          # closed-trade balance (₹, virtual)
    peak_equity = Column(Float, nullable=False)
    max_drawdown_pct = Column(Float, default=0.0)
    day = Column(Date, nullable=True)               # IST day the counters below belong to
    day_start_equity = Column(Float, nullable=True)
    day_trades = Column(Integer, default=0)
    day_stop = Column(String(20), nullable=True)    # why entries stopped today: goal / loss / count
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class VirtualTrade(Base):
    __tablename__ = "virtual_trades"

    id = Column(Integer, primary_key=True, index=True)
    account_key = Column(String(10), nullable=False, index=True)
    direction = Column(String(10), nullable=False)  # LONG or SHORT
    qty = Column(Integer, nullable=False)           # NIFTY units (1 unit = ₹1 per point)
    entry_price = Column(Float, nullable=False)
    sl = Column(Float, nullable=False)
    target = Column(Float, nullable=False)
    entry_ts = Column(DateTime(timezone=True), nullable=False, index=True)
    exit_price = Column(Float, nullable=True)
    exit_ts = Column(DateTime(timezone=True), nullable=True)
    exit_reason = Column(String(20), nullable=True) # target / sl / reverse / time / stale
    cost_rs = Column(Float, default=0.0)
    pnl_rs = Column(Float, nullable=True)           # after cost
    status = Column(String(10), default="OPEN", index=True)  # OPEN or CLOSED
