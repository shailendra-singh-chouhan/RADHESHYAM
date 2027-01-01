"""
GOAT PRO — FastAPI Entry Point
"""

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text, inspect

from database import engine, SessionLocal
from models import Base
import auth
import keepawake
import routes
import strategy
import stocks
import journal
import markets
import scoreboard

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def _auto_migrate():
    """Add missing columns to existing tables. Safe to run on every startup."""
    try:
        inspector = inspect(engine)
        if "trades" not in inspector.get_table_names():
            return  # create_all will handle new tables

        existing = {c["name"] for c in inspector.get_columns("trades")}

        with engine.begin() as conn:
            if "direction" not in existing:
                conn.execute(text("ALTER TABLE trades ADD COLUMN IF NOT EXISTS direction VARCHAR(10)"))
                logger.info("Migration: added direction")

            if "entry_price" not in existing:
                conn.execute(text("ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_price FLOAT"))
                conn.execute(text("UPDATE trades SET entry_price = 0 WHERE entry_price IS NULL"))
                try:
                    conn.execute(text("ALTER TABLE trades ALTER COLUMN entry_price SET NOT NULL"))
                except Exception:
                    pass
                logger.info("Migration: added entry_price")

            if "exit_price" not in existing:
                conn.execute(text("ALTER TABLE trades ADD COLUMN IF NOT EXISTS exit_price FLOAT"))
                logger.info("Migration: added exit_price")

            if "pnl" not in existing:
                conn.execute(text("ALTER TABLE trades ADD COLUMN IF NOT EXISTS pnl FLOAT"))
                logger.info("Migration: added pnl")

            if "status" not in existing:
                conn.execute(text("ALTER TABLE trades ADD COLUMN IF NOT EXISTS status VARCHAR(10) DEFAULT 'OPEN'"))
                logger.info("Migration: added status")

            if "signal_type" not in existing:
                conn.execute(text("ALTER TABLE trades ADD COLUMN IF NOT EXISTS signal_type VARCHAR(10) DEFAULT 'WAIT'"))
                logger.info("Migration: added signal_type")

            if "trade_date" not in existing:
                conn.execute(text("ALTER TABLE trades ADD COLUMN IF NOT EXISTS trade_date TIMESTAMP WITH TIME ZONE DEFAULT NOW()"))
                logger.info("Migration: added trade_date")

        logger.info("Auto-migration complete")
    except Exception as e:
        logger.warning(f"Auto-migration skipped: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: create tables, migrate schema, start background threads. Shutdown: stop threads."""
    logger.info("GOAT PRO starting up...")

    # Create DB tables (new tables only — never alters existing ones)
    Base.metadata.create_all(bind=engine)
    logger.info("Database tables ready")

    # Migrate existing tables (add missing columns that create_all skipped)
    _auto_migrate()

    # Start background pollers
    strategy.start_background_threads(db_session_factory=SessionLocal)

    # Trade journal: rebuild the reasons of trades made before it existed (once)
    journal.start_backfill(SessionLocal)
    scoreboard.start_backfill(SessionLocal)
    markets.start(SessionLocal)

    # Start stock poller
    stocks.start_stock_poller()

    # The free server sleeps without visitors: visit ourselves around market days
    keepawake.start()

    logger.info("All background threads started")

    yield

    # Shutdown
    keepawake.stop()
    strategy.stop_background_threads()
    stocks.stop_stock_poller()
    logger.info("GOAT PRO shut down")


# /docs is off: it was a public form for every button of the server. No CORS: only our own page calls the API.
app = FastAPI(title="GOAT PRO", version="4.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.middleware("http")(auth.guard)
app.add_api_route("/login", auth.login, methods=["GET", "POST"], include_in_schema=False)
app.add_api_route("/logout", auth.logout, methods=["GET"], include_in_schema=False)

app.include_router(routes.router)
