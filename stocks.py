"""
Stock Price Poller — HDFC, SBI, PNB, YES, INFY
(Angel One removed — now uses Yahoo Finance directly)
"""
import time
import threading
import logging
from datetime import datetime

import config

from strategy import get_yf_ltp, shared_state  # write directly into the SAME dict routes.py reads

logger = logging.getLogger(__name__)

# Yahoo Finance tickers (NSE stocks use the .NS suffix)
STOCKS = {
    "HDFC": "HDFCBANK.NS",
    "SBI": "SBIN.NS",
    "PNB": "PNB.NS",
    "YES": "YESBANK.NS",
    "INFY": "INFY.NS",
}

_running = False


def _poll_stocks():
    """Fetch stock prices and write into strategy.shared_state['stocks']."""
    if "stocks" not in shared_state:
        shared_state["stocks"] = {}

    for name, ticker in STOCKS.items():
        try:
            val = get_yf_ltp(ticker)
            if val:
                shared_state["stocks"][name] = {
                    "ltp": val,
                    "last_update": config.get_ist_now().isoformat(),
                    "source": "YAHOO_FINANCE",
                }
        except Exception as e:
            logger.error(f"Stock {name} error: {e}")


def stock_poller_loop():
    """Background thread for stock polling."""
    while _running:
        try:
            _poll_stocks()
        except Exception as e:
            logger.error(f"Stock poller error: {e}")
        time.sleep(30)


def start_stock_poller():
    """Start stock poller thread. Writes directly into strategy.shared_state,
    the same dict routes.py reads from — this fixes a previous bug where
    stock data was written to a different, unused state object."""
    global _running
    if _running:
        return
    _running = True

    t = threading.Thread(target=stock_poller_loop, daemon=True, name="stock_poller")
    t.start()
    logger.info("Stock poller started (Yahoo Finance mode)")


def stop_stock_poller():
    """Stop stock poller thread."""
    global _running
    _running = False
    logger.info("Stock poller stopped")
