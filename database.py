"""
GOAT PRO — Database Engine & Session
"""

import os
import re
import logging
from sqlalchemy import create_engine, text, inspect
from sqlalchemy.orm import sessionmaker, declarative_base

logger = logging.getLogger(__name__)

FALLBACK_URL = "sqlite:///./goatpro_fallback.db"
_PG_URL = re.compile(r"postgres(?:ql)?(?:\+\w+)?://[^\s'\"`]+")


def _clean_url(raw):
    """Accept DATABASE_URL however it was pasted: a bare URL, Neon's
    `psql '...'` snippet, a `DATABASE_URL=...` line, with quotes, spaces or
    line breaks. A PostgreSQL URL always gets the psycopg (v3) driver named:
    SQLAlchemy 2.1+ defaults to it, and naming it means a future default
    change can't crash startup again ("No module named 'psycopg'")."""
    s = (raw or "").strip()
    m = _PG_URL.search(s)
    if m:
        return "postgresql+psycopg://" + m.group(0).split("://", 1)[1]
    return s.strip("'\"` ")


DATABASE_URL = _clean_url(os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/goatpro"))
DB_NOTE = ""  # short, password-free reason when running on the fallback


def _safe_reason(e):
    """First line of the error with URLs and quoted names hidden (no secrets)."""
    line = (str(e).strip().splitlines() or [""])[0]
    line = re.sub(r"\w+://\S+", "<url>", line)
    line = re.sub(r'"[^"]*"', '"…"', line)
    return f"{type(e).__name__}: {line}"[:160]


def _connect_engine():
    """Return (engine, mode). Whatever is wrong with the database — gone,
    unreachable, wrong password, unreadable URL — start on a local SQLite file
    instead of crash-looping, so the dashboard and Daily Brief stay up. (A free
    Render Postgres is deleted 44 days after creation; that kept the service
    down from October to December 2026.) Fallback data lives only until the
    next restart; /health shows "db": "sqlite-fallback" and the reason."""
    global DB_NOTE
    if DATABASE_URL.startswith("sqlite"):
        return create_engine(DATABASE_URL, connect_args={"check_same_thread": False}), "sqlite"
    eng = None
    try:
        if DATABASE_URL.startswith("postgresql+psycopg://"):
            # connect_timeout: fail fast instead of hanging startup.
            # prepare_threshold=None: safe behind poolers (Neon / PgBouncer).
            eng = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300,
                                connect_args={"connect_timeout": 10, "prepare_threshold": None})
            mode = "postgres"
        else:
            eng = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300)
            mode = "other"
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        return eng, mode
    except Exception as e:
        if eng is not None:
            eng.dispose()
        DB_NOTE = _safe_reason(e)
        logger.error("Database not usable (%s) — using local SQLite fallback; "
                     "set DATABASE_URL to a live PostgreSQL URL", DB_NOTE)
        return create_engine(FALLBACK_URL, connect_args={"check_same_thread": False}), "sqlite-fallback"


engine, DB_MODE = _connect_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def _migrate_trades_table():
    """Drop and recreate trades table if schema mismatch detected."""
    try:
        inspector = inspect(engine)
        if "trades" in inspector.get_table_names():
            columns = [c["name"] for c in inspector.get_columns("trades")]
            expected = ["id", "direction", "entry_price", "exit_price", "pnl", "status", "signal_type", "trade_date"]
            if "entry_price" not in columns:
                logger.warning("Trades table schema mismatch — recreating table")
                with engine.connect() as conn:
                    conn.execute(text("DROP TABLE trades CASCADE"))
                    conn.commit()
    except Exception as e:
        logger.error(f"Migration check error: {e}")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    _migrate_trades_table()
    Base.metadata.create_all(bind=engine)
    logger.info("Database tables ready")
