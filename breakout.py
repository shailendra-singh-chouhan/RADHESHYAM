"""
GOAT PRO — पहले घंटे की रेंज (first-hour breakout with the daily trend)

The rule the virtual accounts trade since 23 Dec 2026. Chosen by research.py on 709 days of
hourly NIFTY bars (31 Jan 2024 – 22 Dec 2026), where it was the best of the ideas in both the
older 60% and the newer 40% of the days — a small edge that did NOT reach the pass mark
(t = 1.34 and 1.02, wanted 1.5 in both), so it is an experiment, not a proven method.

  1. Range = high and low of the first hour, 9:15–10:15.
  2. At each full hour after that (11:15, 12:15, 13:15, 14:15) look at the last price:
     the first hour that closes above / below the range decides the day.
  3. Trade only if the break agrees with the daily trend (previous close above / below its
     20-day average). Otherwise no trade that day. At most one trade a day.
  4. Stop: a quarter of the average daily range of the last 14 days. No trailing — hold to 15:25
     (a contract expiring that day: 15:00, before its settlement average starts to count).
"""

import datetime as dt
import logging

import yfinance as yf

import config
from config import IST

logger = logging.getLogger(__name__)

OPEN, HOUR = 33300, 3600
WINDOW_S = 400               # act only this long after the full hour
STOP_ADR = 0.25
_cache = {}


def contexts(period="6mo", now=None, symbol="nifty"):
    """{date: {"pc", "ema20", "adr"}} — what was known before each day opened."""
    now = now or config.get_ist_now()
    hist = yf.Ticker(config.SYMBOLS[symbol]).history(period=period, interval="1d")
    rows = [(i.date(), float(r["High"]), float(r["Low"]), float(r["Close"])) for i, r in hist.iterrows()]
    rows = [r for r in rows if all(x == x and x > 0 for x in r[1:]) and r[0] < now.date()]
    return build_contexts(rows, now.date())


def build_contexts(rows, today):
    out, ema, ranges, pc, ph, pl, last = {}, None, [], None, None, None, None
    for d, h, l, c in rows + [(today, 0, 0, 0)]:
        if len(ranges) >= 20:
            out[d] = {"pc": round(pc, 2), "ema20": round(ema, 2), "adr": round(sum(ranges[-14:]) / 14, 2), "last_day": last,
                      "ph": round(ph, 2), "pl": round(pl, 2)}
        if d == today:
            break
        ema = c if ema is None else ema + (c - ema) * 2 / 21
        ranges.append(h - l)
        pc, ph, pl, last = c, h, l, d
    return out


def today_context(now=None, symbol="nifty"):
    """Today's context, fetched once a day. None if yesterday's data is not there yet."""
    now = now or config.get_ist_now()
    d = now.date()
    if (d, symbol) not in _cache:
        ctx = contexts(now=now, symbol=symbol).get(d)
        if not ctx or (d - ctx["last_day"]).days > 5:
            return None
        for k in [k for k in _cache if k[0] != d]:
            del _cache[k]
        _cache[(d, symbol)] = ctx
    return _cache[(d, symbol)]


def signal(candles, spot, ctx, now_s):
    """The day's state at now_s (seconds since midnight). LONG/SHORT only in the few minutes
    after the hour that broke the range; otherwise WAIT with the reason in words."""
    def wait(hi, en, **v):
        return {"signal": "WAIT", "confidence": 0, "checklist": {}, "note": en, "status": {"hi": hi, "en": en}, "values": v}
    if not ctx or not candles:
        return wait("रोज़ का डेटा अभी नहीं मिला", "daily data not available yet")
    first = [c for c in candles if OPEN <= c[0] < OPEN + HOUR]
    if now_s < OPEN + HOUR:
        return wait("पहले घंटे की रेंज बन रही है (10:15 तक)", "first-hour range is forming (until 10:15)")
    if len(first) < 45:
        return wait("पहले घंटे का डेटा अधूरा — आज सौदा नहीं", "first hour incomplete — no trade today")
    hi_, lo_ = max(c[2] for c in first), min(c[3] for c in first)
    up = ctx["pc"] > ctx["ema20"]
    vals = {"spot": round(spot, 2), "range_high": round(hi_, 2), "range_low": round(lo_, 2), "prev_close": ctx["pc"],
            "ema20_day": ctx["ema20"], "adr": ctx["adr"]}
    h = OPEN + 2 * HOUR
    while h <= min(now_s, OPEN + 5 * HOUR):
        bar = [c for c in candles if h - HOUR <= c[0] < h]
        if not bar or bar[-1][0] < h - 180:
            if now_s - h < WINDOW_S:
                return wait("घंटे के आख़िरी भाव का इंतज़ार", "waiting for the hour's last price", **vals)
            h += HOUR
            continue
        c = bar[-1][4]
        side = 1 if c > hi_ else -1 if c < lo_ else 0
        if side:
            when = f"{h // 3600}:{h % 3600 // 60:02d}"
            word = ("ऊपर", "above") if side > 0 else ("नीचे", "below")
            if (side > 0) != up:
                return wait(f"{when} पर रेंज {word[0]} टूटी, पर बड़ा रुझान उल्टा है — आज सौदा नहीं",
                            f"range broken {word[1]} at {when}, but against the daily trend — no trade today", **vals)
            if now_s - h > WINDOW_S:
                return wait(f"{when} पर रेंज {word[0]} टूटी — आज का मौक़ा हो चुका", f"range broken {word[1]} at {when} — today's one chance is done", **vals)
            s = "up" if side > 0 else "down"
            text = (f"पहले घंटे की रेंज {word[0]} टूटी ({when}) और बड़ा रुझान भी उसी ओर", f"first-hour range broken {word[1]} ({when}) with the daily trend")
            return {"signal": "LONG" if side > 0 else "SHORT", "confidence": 6,
                    "checklist": {f"hour_break_{s}": True, f"daily_trend_{s}": True},
                    "note": text[1], "status": {"hi": text[0], "en": text[1]},
                    "values": dict(vals, hour_close=round(c, 2)), "stop_pts": round(STOP_ADR * ctx["adr"], 2)}
        h += HOUR
    t = ("ऊपर", "up") if up else ("नीचे", "down")
    if now_s > OPEN + 5 * HOUR + WINDOW_S:
        return wait("आज रेंज नहीं टूटी — सौदा नहीं", "range not broken today — no trade", **vals)
    return wait(f"रेंज {lo_:,.0f}–{hi_:,.0f} के टूटने का इंतज़ार · बड़ा रुझान {t[0]}", f"waiting for a break of {lo_:,.0f}–{hi_:,.0f} · daily trend {t[1]}", **vals)
