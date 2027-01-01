"""
GOAT PRO: keeps the free Render instance awake around market days.

Render's free tier sleeps after 15 minutes without a visitor, and a sleeping server records no
prices and takes no virtual trades (1 Jan 2027). The GitHub job meant to prevent that runs only
about twice a day, so the server now also visits its own public address every 10 minutes.

It rests from 16:30 before a weekend or holiday until 18:00 on the eve of the next session: that saves Render's free hours (750 a month). A sleeping
server cannot wake itself; .github/workflows/keep-awake.yml does that before the market opens.
"""

import datetime as dt
import logging
import os
import threading
import urllib.request

import config

logger = logging.getLogger(__name__)

EVERY_S = 600
_stop = threading.Event()


def needed(now):
    """True from 18:00 on the eve of a session until 16:30 on that session's day, and all night between two sessions."""
    today, next_day = config.is_trading_day(now.date()), config.is_trading_day(now.date() + dt.timedelta(days=1))
    if today and now.time() < dt.time(16, 30):
        return True
    return next_day and (today or now.time() >= dt.time(18, 0))


def _run(url):
    while not _stop.wait(EVERY_S):
        try:
            if needed(config.get_ist_now()):
                with urllib.request.urlopen(url, timeout=60) as r:
                    r.read(200)
        except Exception as e:
            logger.warning(f"Keep-awake visit failed: {e}")


def start():
    """Only on Render, which sets RENDER_EXTERNAL_URL itself."""
    base = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    if not base.startswith("https://"):
        return False
    _stop.clear()
    threading.Thread(target=_run, args=(base + "/health",), daemon=True, name="keep_awake").start()
    return True


def stop():
    _stop.set()
