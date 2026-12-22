"""
GOAT PRO — Configuration & Symbols
(Angel One removed — all live data now sourced from Yahoo Finance)
"""

import os
import datetime
import pytz

# ─── Safety Toggle ──────────────────────────────────────────────────
AUTO_TRADE_ENABLED = os.getenv("AUTO_TRADE_ENABLED", "false").lower() == "true"

# ─── Yahoo Finance Symbol Map ────────────────────────────────────────
# internal name -> Yahoo Finance ticker
SYMBOLS = {
    "nifty": "^NSEI",
    "banknifty": "^NSEBANK",
    "finnifty": "NIFTY_FIN_SERVICE.NS",
    "sensex": "^BSESN",
    "crudeoil": "CL=F",
    "gold": "GC=F",
    "silver": "SI=F",
    "usdinr": "INR=X",
    "midcap": "^NSEMDCP50",
    "vix": "^INDIAVIX",
}

# ─── Poller Intervals ───────────────────────────────────────────────
PRICE_POLL_INTERVAL = 15       # yfinance — no need to hammer every 5s
INDICATOR_POLL_INTERVAL = 180
PRICE_MAX_AGE_S = 300          # an older NIFTY price never opens or closes a virtual trade

# ─── Risk Limits ────────────────────────────────────────────────────
MAX_DAILY_LOSS = 5000          # Rs per day (paper)
NIFTY_LOT_SIZE = 65            # P&L points x lot size = Rs
MAX_TRADE_LOSS = 2000

# ─── Strategy Parameters ───────────────────────────────────────────
RSI_PERIOD = 14
EMA_FAST = 9
EMA_SLOW = 21
SUPERTREND_PERIOD = 10
SUPERTREND_MULTIPLIER = 3
ORB_MINUTES = 15
MIN_SIGNAL_CONFIDENCE = 4
ORB_BUFFER_PCT = 0.20          # breakout must clear ORB range by 20%...
ORB_MIN_BUFFER = 15            # ...but never by less than 15 points

# ─── Database ───────────────────────────────────────────────────────
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/goatpro")

# ─── Time & Market Status Utilities ──────────────────────────────────
IST = pytz.timezone("Asia/Kolkata")


def get_ist_now():
    """Current time localized to Indian Standard Time (IST)."""
    return datetime.datetime.now(IST)


# Weekdays without trading (equity and equity derivatives). 2027: BSE notice 20261222-8 of
# 22 Dec 2026; NSE's list is the same. Muhurat trading on 29 Oct 2027 is not simulated.
HOLIDAYS = {datetime.date(2026, 12, 25)} | {datetime.date(2027, m, d) for m, d in (
    (1, 26), (3, 10), (3, 22), (3, 26), (4, 14), (4, 15), (4, 19), (5, 17), (6, 16), (10, 29))}


def is_trading_day(d):
    return d.weekday() < 5 and d not in HOLIDAYS


def market_phase(now=None):
    """What the market is doing, in words. Rules in force since 7 Dec 2026."""
    now = now or get_ist_now()
    t, T = now.time(), datetime.time
    if not is_trading_day(now.date()):
        return {"key": "HOLIDAY", "hi": "आज बाज़ार बंद है", "en": "No trading today"}
    for until, key, hi, en in (
        (T(9, 0), "PRE_MARKET", "बाज़ार 9:15 पर खुलेगा", "Market opens at 9:15"),
        (T(9, 15), "PRE_OPEN", "प्री-ओपन: शुरुआती भाव तय हो रहा है (9:00–9:15)", "Pre-open: opening price being set (9:00–9:15)"),
        (T(15, 30), "OPEN", "बाज़ार खुला है (शेयर 3:30 तक, F&O 3:45 तक)", "Market open (shares till 15:30, F&O till 15:45)"),
        (T(15, 40), "CLOSING_AUCTION", "बंद भाव की नीलामी (3:30–3:40), F&O 3:45 तक", "Closing auction (15:30–15:40), F&O till 15:45"),
        (T(15, 45), "FNO_ONLY", "केवल F&O चालू (3:45 तक)", "Only F&O trades (till 15:45)")):
        if t < until:
            return {"key": key, "hi": hi, "en": en}
    return {"key": "CLOSED", "hi": "बाज़ार बंद", "en": "Market closed"}


def get_market_status():
    """Real market-hours check: NSE trades Mon-Fri, 9:15 AM - 3:30 PM IST.
    (No more hardcoded 'always OPEN' — that was a troubleshooting hack
    left in by a previous edit and has been removed.)"""
    now = get_ist_now()
    if not is_trading_day(now.date()):       # weekend or exchange holiday
        return "CLOSED"
    open_time = now.replace(hour=9, minute=15, second=0, microsecond=0)
    close_time = now.replace(hour=15, minute=30, second=0, microsecond=0)
    if now < open_time:
        return "PRE_MARKET"
    if now > close_time:
        return "CLOSED"
    return "OPEN"
