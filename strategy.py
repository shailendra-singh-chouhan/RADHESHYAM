"""
Strategy Engine — Price polling, indicators, signals, real data fetchers
(Angel One fully removed — all live prices now sourced from Yahoo Finance)
"""

import math
import time
import threading
import logging
from datetime import datetime

import requests
import yfinance as yf

import indicators
import trading
import config
import breakout
import brief
import replay
import scoreboard
import virtual
from config import SYMBOLS, AUTO_TRADE_ENABLED

logger = logging.getLogger(__name__)

# ─── Shared state (read by routes.py) ───────────────────────────────
shared_state = {
    "spot": 0,
    "day_open": 0,
    "day_high": None,
    "day_low": None,
    "prev_close": None,
    "spot_time": None,          # exchange time of the NIFTY price
    "banknifty": 0,
    "finnifty": 0,
    "sensex": 0,
    "crudeoil": 0,
    "gold": 0,
    "silver": 0,
    "usdinr": 0,
    "midcap": 0,
    "vix": 0,
    "market_status": "CLOSED",
    "risk_ok": True,
    "risk_message": "",
    "auto_trade": {"action": "disabled", "reason": "Off by default"},
    "session_pnl_rs": 0,
    "win_rate": 0,
    "total_trades": 0,
    "institutional_stats": {
        "fii_long": 0, "fii_short": 0, "fii_net": 0,
        "dii_long": 0, "dii_short": 0, "dii_net": 0,
        "win_rate": 0, "total_trades": 0, "status": "Live"
    },
    "options_contract": {
        "index": "NIFTY", "strike": 24250, "option_type": "PE",
        "symbol": "NIFTY 24250 PE", "premium_estimate": "Opens at 9:15 AM"
    },
    "oi_data": {"call_oi": 0, "put_oi": 0, "pcr": 0, "max_pain": 0},
    "greeks": {"iv": 0, "delta": 0, "theta": 0, "gamma": 0, "vega": 0},
    "alerts": [],
    "stocks": {},
    "indicators": {
        "rsi": 50, "ema9": 0, "ema21": 0, "vwap_approx": 0,
        "macd": {"macd": 0, "signal": 0},
        "supertrend": {"trend": "WAIT", "value": 0}
    },
    "global": {"kospi": 0, "nasdaq": 0, "dji": 0},
    "active_trade": None,
    "real_signal": {"signal": "WAIT", "confidence": 0, "checklist": {}, "note": ""},
    "last_update": "",
    "data_source": "YAHOO_FINANCE",
}

latest_prices = {}
_thread_running = False


# ─── Yahoo Finance Price Fetch ──────────────────────────────────────
def get_yf_ltp(ticker: str):
    """Fetch last traded price for a Yahoo Finance ticker. Returns None on failure."""
    try:
        t = yf.Ticker(ticker)
        fast = t.fast_info
        val = getattr(fast, "last_price", None)
        if val and val > 0:
            return round(float(val), 2)
        hist = t.history(period="1d", interval="1m")
        if not hist.empty:
            return round(float(hist["Close"].iloc[-1]), 2)
    except Exception as e:
        logger.error(f"yfinance LTP error for {ticker}: {e}")
    return None


def _epoch(v):
    """Seconds since 1970 from Yahoo's regularMarketTime (number or timestamp), or None."""
    try:
        return float(v.timestamp()) if hasattr(v, "timestamp") else float(v)
    except (TypeError, ValueError):
        return None


def get_index_quote(ticker: str):
    """{"price", "ts", "open", "high", "low", "prev_close"} for an index, or None.

    Fixed 22 Dec 2026: fast_info.last_price is the last row of Yahoo's daily table, which
    for a while can end at the PREVIOUS day (17:40-17:49 on 22 Dec the page showed
    25,562.60, the 21 Dec close, instead of 25,465.20). In market hours such a price could
    close a virtual trade by mistake. This price comes with its own time (ts)."""
    try:
        t = yf.Ticker(ticker)
        hist = t.history(period="5d", interval="1d")
        md = t.get_history_metadata() or {}
        price, ts = md.get("regularMarketPrice"), _epoch(md.get("regularMarketTime"))
        if not price or float(price) <= 0 or ts is None:
            return None
        day = datetime.fromtimestamp(ts, config.IST).date()
        q = {"price": round(float(price), 2), "ts": ts, "open": None, "high": None, "low": None, "prev_close": None}
        for idx, row in hist.iterrows():
            d = idx.date()
            if d == day:
                for k, col in (("open", "Open"), ("high", "High"), ("low", "Low")):
                    v = float(row[col])
                    if v > 0:                     # False for NaN too
                        q[k] = round(v, 2)
            elif d < day and float(row["Close"]) > 0:
                q["prev_close"] = round(float(row["Close"]), 2)
        return q
    except Exception as e:
        logger.error(f"yfinance quote error for {ticker}: {e}")
        return None


def price_usable(ts, now=None):
    """May this NIFTY price move the virtual accounts? It must be at most PRICE_MAX_AGE_S
    old. From the 15:00 exits on, today's last price is accepted even if the feed is stuck,
    so that a trade can still be squared off."""
    if ts is None:
        return False
    now = now or config.get_ist_now()
    age = now.timestamp() - ts
    if -120 <= age <= config.PRICE_MAX_AGE_S:
        return True
    return now.hour >= 15 and datetime.fromtimestamp(ts, config.IST).date() == now.date()


def get_yf_candles(ticker: str):
    """Fetch today's 1-minute candles for a Yahoo Finance ticker.
    Returns list of (seconds_since_midnight_IST, open, high, low, close)."""
    try:
        t = yf.Ticker(ticker)
        hist = t.history(period="1d", interval="1m")
        if hist.empty:
            return []
        candles = []
        for idx, row in hist.iterrows():
            ist_time = idx.tz_convert("Asia/Kolkata") if idx.tzinfo else idx
            seconds = ist_time.hour * 3600 + ist_time.minute * 60
            candles.append((seconds, float(row["Open"]), float(row["High"]),
                             float(row["Low"]), float(row["Close"])))
        return candles
    except Exception as e:
        logger.error(f"yfinance candle error for {ticker}: {e}")
        return []


# ─── Greeks (Black-Scholes Approx) ──────────────────────────────────
def calculate_greeks(spot, strike, option_type, dte=5, iv_percent=15):
    """Black-Scholes approximation for ATM options."""
    try:
        iv = iv_percent / 100
        t = max(dte, 0.5) / 365
        sqrt_t = math.sqrt(t)
        d1 = (math.log(spot / strike) + (0.07 + 0.5 * iv * iv) * t) / (iv * sqrt_t)
        d2 = d1 - iv * sqrt_t
        nd1 = 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
        gamma = (1 / (spot * iv * sqrt_t)) * (1 / math.sqrt(2 * math.pi)) * math.exp(-d1 * d1 / 2)
        vega = spot * sqrt_t * gamma / 100
        theta = -(spot * iv * gamma * d1) / (2 * sqrt_t) / 365

        if option_type.upper() == "PE":
            delta = nd1 - 1
            theta = abs(theta)
        else:
            delta = nd1

        return {
            "iv": round(iv_percent, 2),
            "delta": round(delta, 4),
            "theta": round(theta, 2),
            "gamma": round(gamma, 6),
            "vega": round(vega, 2),
            "source": "BS_APPROX"
        }
    except Exception:
        return {"iv": 0, "delta": 0, "theta": 0, "gamma": 0, "vega": 0, "source": "BS_APPROX"}


# ─── Real Data Fetchers ────────────────────────────────────────────
def _fetch_global_indices():
    """Fetch global indices from Yahoo Finance."""
    result = {"kospi": 0, "nasdaq": 0, "dji": 0}
    try:
        for name, ticker in [("kospi", "^KS11"), ("nasdaq", "^IXIC"), ("dji", "^DJI")]:
            val = get_yf_ltp(ticker)
            if val:
                result[name] = val
    except Exception as e:
        logger.error(f"Global indices error: {e}")
    result["source"] = "YAHOO_FINANCE"
    return result


def _fetch_real_option_chain(spot):
    """Fetch OI data from NSE India option chain. Independent of Angel One."""
    result = {"call_oi": 0, "put_oi": 0, "pcr": 0, "max_pain": 0, "source": "FALLBACK_SPOT_ONLY"}
    try:
        url = "https://www.nseindia.com/api/option-chain-indices?symbol=NIFTY"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept": "application/json",
        }
        s = requests.Session()
        s.get("https://www.nseindia.com", headers=headers, timeout=5)
        resp = s.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            records = data.get("records", {}).get("data", [])
            if not records:
                return result
            total_ce_oi = 0
            total_pe_oi = 0
            pain_map = {}
            for r in records:
                ce = r.get("CE", {})
                pe = r.get("PE", {})
                strike = int(r.get("strikePrice", 0))
                ce_oi = int(ce.get("openInterest", 0) or 0)
                pe_oi = int(pe.get("openInterest", 0) or 0)
                total_ce_oi += ce_oi
                total_pe_oi += pe_oi
                pain_map[strike] = pain_map.get(strike, 0) + ce_oi + pe_oi
            max_pain = max(pain_map, key=pain_map.get) if pain_map else round(spot / 50) * 50
            pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 0
            result = {
                "call_oi": total_ce_oi,
                "put_oi": total_pe_oi,
                "pcr": pcr,
                "max_pain": max_pain,
                "source": "NSE_LIVE"
            }
    except Exception as e:
        logger.error(f"Option chain error: {e}")
    if result.get("max_pain", 0) == 0 and spot > 0:
        result["max_pain"] = round(spot / 50) * 50
    return result


def _fetch_real_fii_dii():
    """Fetch FII/DII data from NSE India. Independent of Angel One."""
    result = {
        "fii_long": 0, "fii_short": 0, "fii_net": 0,
        "dii_long": 0, "dii_short": 0, "dii_net": 0,
        "status": "Live"
    }
    try:
        url = "https://www.nseindia.com/api/fiidiiTradeRpt"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept": "application/json",
        }
        s = requests.Session()
        s.get("https://www.nseindia.com", headers=headers, timeout=5)
        resp = s.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            for day in data[:1]:
                result["fii_long"] = float(day.get("FIINetBuy", {}).get("grossBuy", 0) or 0)
                result["fii_short"] = float(day.get("FIINetBuy", {}).get("grossSell", 0) or 0)
                result["fii_net"] = float(day.get("FIINetBuy", {}).get("netBuy", 0) or 0)
                result["dii_long"] = float(day.get("DIINetBuy", {}).get("grossBuy", 0) or 0)
                result["dii_short"] = float(day.get("DIINetBuy", {}).get("grossSell", 0) or 0)
                result["dii_net"] = float(day.get("DIINetBuy", {}).get("netBuy", 0) or 0)
                result["status"] = "Live (NSE)"
    except Exception as e:
        logger.error(f"FII/DII error: {e}")
    return result


# ─── ORB (opening range = the first ORB_MINUTES of trading, 9:15–9:30) ─
# Fixed 22 Dec 2026: the old window was 9:00–9:15, which in Yahoo's data holds only
# the single 9:15 candle (it carries the pre-open jump), so on 21 Dec "ORB breakdown"
# stayed true all day and gave every SHORT a free point. The range is now also
# forgotten when a new day starts, and never taken from yesterday's candles.
MARKET_OPEN_MIN = 9 * 60 + 15
_orb_high = None
_orb_low = None
_orb_set = False
_orb_day = None


def orb_range(candles, minutes=None):
    """(high, low) of the first `minutes` 1-minute candles from 9:15, or None until that
    range is complete (a later candle exists). Candles: (seconds_since_midnight, o, h, l, c)."""
    minutes = minutes or config.ORB_MINUTES
    start, end = MARKET_OPEN_MIN, MARKET_OPEN_MIN + minutes
    first = [c for c in candles or [] if start <= c[0] // 60 < end]
    if not first or not any(c[0] // 60 >= end for c in candles):
        return None
    return max(c[2] for c in first), min(c[3] for c in first)


def _update_orb(candles):
    """Set today's opening range once it is complete (live engine only)."""
    global _orb_high, _orb_low, _orb_set, _orb_day
    now = config.get_ist_now()
    if _orb_day != now.date():               # new trading day: forget yesterday's range
        _orb_high = _orb_low = None
        _orb_set = False
        _orb_day = now.date()
    if _orb_set or not candles:
        return
    now_s = now.hour * 3600 + now.minute * 60
    if not (now_s - 600 <= candles[-1][0] <= now_s + 120):
        return                               # before the open Yahoo still returns yesterday's candles
    rng = orb_range(candles)
    if rng:
        _orb_high, _orb_low = rng
        _orb_set = True
        logger.info(f"ORB set: H={_orb_high} L={_orb_low}")


def _no_data_signal(reason):
    """ENGINE BLIND: no usable data. This is NOT 'WAIT' — WAIT means we looked and see no edge."""
    return {"signal": "NO_DATA", "confidence": 0, "checklist": {}, "note": f"ENGINE BLIND — {reason}",
            "data_source": shared_state.get("data_source", "NONE"),
            "data_age_seconds": None}


_LIVE_ORB = object()


def compute_real_signal(candles, spot, orb=_LIVE_ORB, publish=True, side=None):
    """Compute GOAT signal from indicators.

    orb: the live engine leaves it out and the day's stored range is used; the replay lab
    passes (high, low) or None. publish=False keeps the dashboard's indicator panel as it is. side: only for the journal —
    return that side's checks even if the score is below 4."""
    if not candles or len(candles) < 21:
        return _no_data_signal("Not enough candles")

    closes = [c[4] for c in candles]
    highs = [c[2] for c in candles]
    lows = [c[3] for c in candles]

    rsi = indicators.calc_rsi(closes, 14)
    ema9 = indicators.calc_ema(closes, 9)
    ema21 = indicators.calc_ema(closes, 21)
    vwap = indicators.calc_vwap_approx(candles)
    macd_line, signal_line = indicators.calc_macd(closes)
    st_trend, st_val = indicators.calc_supertrend(highs, lows, closes, 10, 3)

    # ORB with buffer: must clear the range by 20% of its width (min 15 pts)
    orb_hi, orb_lo = (_orb_high, _orb_low) if orb is _LIVE_ORB else (orb or (None, None))
    orb_breakdown = orb_breakout = False
    if orb_hi and orb_lo:
        buf = max(config.ORB_MIN_BUFFER, config.ORB_BUFFER_PCT * (orb_hi - orb_lo))
        orb_breakdown = spot < orb_lo - buf
        orb_breakout = spot > orb_hi + buf
    below_vwap = spot < vwap
    above_vwap = spot > vwap
    ema_bearish = ema9 < ema21
    ema_bullish = ema9 > ema21
    # RSI: a side only scores in its OWN zone (no free point for both sides).
    # Bearish 25-40, bullish 60-75; >75 / <25 = exhausted = no point; 40-60 = no point.
    rsi_not_oversold = 25 <= rsi <= 40
    rsi_not_overbought = 60 <= rsi <= 75
    macd_bearish = macd_line < signal_line
    macd_bullish = macd_line > signal_line
    supertrend_sell = st_trend == "SELL"
    supertrend_buy = st_trend == "BUY"

    short_score = sum([orb_breakdown, below_vwap, ema_bearish, rsi_not_oversold, macd_bearish, supertrend_sell])
    long_score = sum([orb_breakout, above_vwap, ema_bullish, rsi_not_overbought, macd_bullish, supertrend_buy])

    if (short_score >= 4 and side is None) or side == "SHORT":
        sig = "SHORT"
        conf = short_score
        checklist = {
            "orb_breakdown": orb_breakdown, "below_vwap": below_vwap,
            "ema_bearish": ema_bearish, "rsi_not_oversold": rsi_not_oversold,
            "macd_bearish": macd_bearish, "supertrend_sell": supertrend_sell
        }
        note = f"{conf}/6 checks agree" + (" — ORB breakdown confirmed" if orb_breakdown else " — trend confirmed (no ORB)")
    elif long_score >= 4 or side == "LONG":
        sig = "LONG"
        conf = long_score
        checklist = {
            "orb_breakout": orb_breakout, "above_vwap": above_vwap,
            "ema_bullish": ema_bullish, "rsi_not_overbought": rsi_not_overbought,
            "macd_bullish": macd_bullish, "supertrend_buy": supertrend_buy
        }
        note = f"{conf}/6 checks agree"
    else:
        sig = "WAIT"
        conf = max(short_score, long_score)
        checklist = {}
        note = f"No strong signal (short={short_score}, long={long_score})"

    if publish:
        shared_state["indicators"] = {
            "rsi": round(rsi, 1),
            "ema9": round(ema9, 2),
            "ema21": round(ema21, 2),
            "vwap_approx": round(vwap, 2),
            "macd": {"macd": round(macd_line, 2), "signal": round(signal_line, 2)},
            "supertrend": {"trend": st_trend, "value": round(st_val, 2)}
        }

    values = {"spot": round(spot, 2), "vwap": round(vwap, 2), "ema9": round(ema9, 2), "ema21": round(ema21, 2),
              "rsi": round(rsi, 1), "macd": round(macd_line, 2), "macd_signal": round(signal_line, 2),
              "supertrend": round(st_val, 2), "orb_high": orb_hi, "orb_low": orb_lo,
              "day_high": round(max(highs), 2), "day_low": round(min(lows), 2)}
    pick = lambda up, down: 1 if up else -1 if down else 0        # each indicator's own direction (scoreboard.py)
    votes = {"orb": pick(orb_breakout, orb_breakdown), "vwap": pick(above_vwap, below_vwap), "ema": pick(ema_bullish, ema_bearish),
             "rsi": pick(rsi_not_overbought, rsi_not_oversold), "macd": pick(macd_bullish, macd_bearish),
             "supertrend": pick(supertrend_buy, supertrend_sell)}
    return {"signal": sig, "confidence": conf, "checklist": checklist, "note": note, "values": values, "votes": votes,
            "data_source": shared_state.get("data_source", "UNKNOWN"),
            "data_age_seconds": 0}


_db_factory = None  # set in start_background_threads; used by the price poller


# ─── Price Poller (runs every 15s) ──────────────────────────────────
def price_poller():
    """Background thread — fetch all prices every 15 seconds via Yahoo Finance."""
    global latest_prices

    while _thread_running:
        try:
            nifty_ts = None
            for name, ticker in SYMBOLS.items():
                if name in ("nifty", "vix"):       # these two drive the virtual accounts: dated price only
                    q = get_index_quote(ticker)
                    val = q["price"] if q else None
                    if q and name == "nifty":
                        nifty_ts = q["ts"]
                        shared_state["day_open"] = q["open"] or 0
                        shared_state["day_high"] = q["high"]
                        shared_state["day_low"] = q["low"]
                        shared_state["prev_close"] = q["prev_close"]
                        shared_state["spot_time"] = datetime.fromtimestamp(nifty_ts, config.IST).isoformat(timespec="seconds")
                else:
                    val = get_yf_ltp(ticker)
                if val and val > 0:
                    latest_prices[name] = val
                    shared_state[name] = val

            shared_state["spot"] = latest_prices.get("nifty", 0)
            shared_state["market_status"] = config.get_market_status()
            shared_state["last_update"] = config.get_ist_now().isoformat()
            shared_state["data_source"] = "YAHOO_FINANCE"

            # Virtual accounts (1000% plan): stop-loss / target / 3:15 square-off
            # (only on a fresh, dated price — never on an old or a previous day's one)
            if price_usable(nifty_ts):
                virtual.on_price(_db_factory, shared_state["spot"], vix=shared_state.get("vix"))
                scoreboard.on_price(_db_factory, shared_state["spot"], shared_state.get("vix"))

        except Exception as e:
            logger.error(f"Price poller error: {e}")

        time.sleep(config.PRICE_POLL_INTERVAL)


# ─── Indicator Poller (runs every 180s) ────────────────────────────
def indicator_poller(db_session_factory=None):
    """Background thread — compute indicators and signal every 3 minutes."""
    global _orb_set
    _orb_set = False

    while _thread_running:
        try:
            # Daily Brief: after 15:50 IST, build and save today's brief once
            brief.maybe_build_eod(db_session_factory)
            # Replay lab: after 15:55 IST, replay the last 5 days once (own thread, own DB)
            replay.maybe_run_daily(db_session_factory)

            spot = shared_state.get("spot", 0)
            if spot <= 0:
                time.sleep(config.INDICATOR_POLL_INTERVAL)
                continue

            candles = get_yf_candles(SYMBOLS["nifty"])

            if not candles or len(candles) < 21:
                shared_state["real_signal"] = _no_data_signal("no candle data from source")
            if candles and len(candles) >= 21:
                # one source for the check: if the polled price is off the last candle by
                # more than 0.3% (an old quote), use the candle's close
                if abs(spot - candles[-1][4]) > 0.003 * candles[-1][4]:
                    logger.warning(f"Spot {spot} does not match the last candle {candles[-1][4]} — using the candle")
                    spot = round(candles[-1][4], 2)
                _update_orb(candles)
                signal = compute_real_signal(candles, spot)
                shared_state["real_signal"] = signal

                # Virtual accounts (1000% plan): act on this new engine check
                # (since 23 Dec 2026 they trade breakout.py; the 6-check signal above is still shown and logged)
                now = config.get_ist_now()
                ctx = breakout.today_context(now)
                trade_signal = breakout.signal(candles, spot, ctx, now.hour * 3600 + now.minute * 60 + now.second)
                shared_state["trade_signal"] = trade_signal
                virtual.set_status(trade_signal["status"], round(breakout.STOP_ADR * ctx["adr"], 2) if ctx else None)
                virtual.on_signal(db_session_factory, trade_signal, spot, candles, vix=shared_state.get("vix"))
                scoreboard.on_check(db_session_factory, signal, trade_signal, spot, candles, ctx, shared_state.get("vix"))

                if AUTO_TRADE_ENABLED and db_session_factory:
                    db = db_session_factory()
                    try:
                        trading.process_auto_signal(db)
                    finally:
                        db.close()

            # Daily Brief: remember what the engine saw (market hours only)
            brief.log_signal(db_session_factory, shared_state["real_signal"], spot)

            oi = shared_state.get("oi_data", {})
            strike = oi.get("max_pain", round(spot / 50) * 50)
            greeks = calculate_greeks(spot=spot, strike=strike, option_type="PE", dte=5, iv_percent=15)
            shared_state["greeks"] = greeks

            shared_state["options_contract"] = {
                "index": "NIFTY",
                "strike": strike,
                "option_type": "PE",
                "symbol": f"NIFTY {strike} PE",
                "premium_estimate": "Opens at 9:15 AM"
            }

            oi_data = _fetch_real_option_chain(spot)
            shared_state["oi_data"] = oi_data

            fii_dii = _fetch_real_fii_dii()
            shared_state["institutional_stats"] = fii_dii

            globals_data = _fetch_global_indices()
            shared_state["global"] = globals_data

            max_pain = oi_data.get("max_pain", 0)
            if max_pain and spot > 0 and abs(spot - max_pain) < 15:
                alert = {
                    "time": config.get_ist_now().strftime("%H:%M:%S"),
                    "badge": "INFO",
                    "msg": f"Market near max pain {max_pain}",
                    "px": spot
                }
                alerts = shared_state.get("alerts", [])
                alerts.insert(0, alert)
                shared_state["alerts"] = alerts[:10]

        except Exception as e:
            logger.error(f"Indicator poller error: {e}")

        time.sleep(config.INDICATOR_POLL_INTERVAL)


# ─── Thread Management ──────────────────────────────────────────────
def start_background_threads(db_session_factory=None):
    """Start price and indicator poller threads."""
    global _thread_running
    if _thread_running:
        return

    _thread_running = True
    global _db_factory
    _db_factory = db_session_factory

    t1 = threading.Thread(target=price_poller, daemon=True, name="price_poller")
    t1.start()

    t2 = threading.Thread(target=indicator_poller, args=(db_session_factory,), daemon=True, name="indicator_poller")
    t2.start()

    logger.info("Background pollers started (Yahoo Finance mode — Angel One removed)")


def stop_background_threads():
    """Stop all background threads."""
    global _thread_running
    _thread_running = False
    logger.info("Background pollers stopped")
