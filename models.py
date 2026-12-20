"""
GOAT PRO — Database Models
Trade        : paper trades (unchanged)
SignalLog    : one row per engine signal check during market hours (for the Daily Brief)
DailyBrief   : the saved end-of-day brief, one row per IST trading day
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
