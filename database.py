"""
GOAT PRO — Database Engine & Session
"""

import os
import logging
from sqlalchemy import create_engine, text, inspect
from sqlalchemy.orm import sessionmaker, declarative_base

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/goatpro")

# SQLAlchemy 2.1+ uses the psycopg (v3) driver by default. Name it explicitly,
# so the app never depends on that default again (Render gives postgres:// or
# postgresql://). Missing driver = "No module named 'psycopg'" crash at startup.
for _prefix in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(_prefix):
        DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len(_prefix):]
        break

FALLBACK_URL = "sqlite:///./goatpro_fallback.db"


def _connect_engine():
    """Return (engine, mode). If PostgreSQL can't be reached, start on a local
    SQLite file instead of crash-looping, so the dashboard and Daily Brief stay
    up. A free Render Postgres is deleted 44 days after creation; that is what
    kept the service down from October to December 2026. In fallback mode data
    lives only until the next restart — /health shows "db": "sqlite-fallback"."""
    if DATABASE_URL.startswith("postgresql"):
        # connect_timeout: fail fast instead of hanging startup.
        # prepare_threshold=None: safe behind poolers (Neon / PgBouncer).
        pg = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300,
                           connect_args={"connect_timeout": 10, "prepare_threshold": None})
        try:
            with pg.connect() as conn:
                conn.execute(text("SELECT 1"))
            return pg, "postgres"
        except Exception as e:
            pg.dispose()
            logger.error("PostgreSQL not reachable (%s) — using local SQLite fallback; "
                         "set DATABASE_URL to a live database", str(e).splitlines()[0][:200])
            return create_engine(FALLBACK_URL, connect_args={"check_same_thread": False}), "sqlite-fallback"
    if DATABASE_URL.startswith("sqlite"):
        return create_engine(DATABASE_URL, connect_args={"check_same_thread": False}), "sqlite"
    return create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300), "other"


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
