"""
GOAT PRO — संकेत-शोध (signal research)

The deep replay of 22 Dec 2026 showed that the engine's signal, not its exits, loses the
money. This module looks for a better one on far more days than the replay lab can: about
two years of hourly NIFTY bars (Yahoo's limit) and 60 days of 5-minute bars.

How it stays honest:
  * Every idea is a known, simple one (opening-range breakout, daily trend, gap, late-day
    momentum, previous day's high/low) and its opposite. The full list is tried and counted.
  * The first 60% of the days choose, the last 40% check. The pass mark below was fixed
    before the first run.
  * One lot per trade, option price by Black-Scholes with that day's opening India VIX,
    brokerage, charges and slippage included — the same formulas as virtual.py.
Limits: hourly bars hide the path inside the hour (a stop is assumed hit if the bar touched
it); the weekly expiry is taken as Tuesday throughout. Educational, not advice.
"""

import datetime as dt
import math
import time

import yfinance as yf

import config
import filters
import virtual
from config import IST, NIFTY_LOT_SIZE

TRAIN = 0.6
MIN_T = 1.5            # t-value of the average trade needed in BOTH parts
MIN_TEST_N = 30
STOPS = (0.25, 0.5, 1.0)                 # x the average daily range of the last 14 days
INSTRUMENTS = ("atm", "itm200", "spread200")   # ATM option · 200 pts in the money · ATM bought + 200 pts further sold
LAST_ENTRY = (14 * 60 + 45) * 60
EXIT_SEC = (15 * 60 + 15) * 60


def fetch_bars(interval, period):
    hist = yf.Ticker(config.SYMBOLS.get("nifty", "^NSEI")).history(period=period, interval=interval)
    days = {}
    for idx, row in hist.iterrows():
        t = idx.tz_convert(IST)
        b = (t.hour * 3600 + t.minute * 60, float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]))
        if 33300 <= b[0] < 55800 and all(x == x and x > 0 for x in b[1:]):
            days.setdefault(t.date(), []).append(b)
    return days


def fetch_vix():
    h = yf.Ticker(config.SYMBOLS.get("vix", "^INDIAVIX")).history(period="5y", interval="1d")
    return {i.date(): float(r["Open"]) for i, r in h.iterrows() if float(r["Open"]) > 0}


def prepare(days, vix, minutes):
    """One dict per full day, holding only what was known before that day opened."""
    out, closes, ranges, ema, prev = [], [], [], None, None
    full = 375 // minutes
    last_vix = None
    for d in sorted(days):
        bars = sorted(days[d])
        if len(bars) < full - 1:
            continue
        hi, lo, close = max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4]
        last_vix = vix.get(d, last_vix)
        if len(ranges) >= 14 and prev and last_vix:
            out.append({"day": d, "bars": bars, "vix": last_vix, "ema20": ema, "adr": sum(ranges[-14:]) / 14,
                        "pc": prev[2], "ph": prev[0], "pl": prev[1], "ret5": prev[2] / closes[-6] - 1 if len(closes) > 5 else 0,
                        "step": minutes * 60})
        closes.append(close)
        ranges.append(hi - lo)
        ema = close if ema is None else ema + (close - ema) * 2 / 21
        prev = (hi, lo, close)
    return out


# ─── Ideas: each returns (direction +1/-1, index of the bar at whose close we enter) or None ───
def _breakout(D, hi, lo, start, buf=0.0):
    for i, b in enumerate(D["bars"]):
        end = b[0] + D["step"]
        if end <= start:
            continue
        if end > LAST_ENTRY:
            return None
        if b[4] > hi + buf:
            return 1, i
        if b[4] < lo - buf:
            return -1, i
    return None


def orb(D, minutes=60, buf=0.0, trend=False):
    end = 33300 + minutes * 60
    first = [b for b in D["bars"] if b[0] + D["step"] <= end]
    if not first:
        return None
    r = _breakout(D, max(b[2] for b in first), min(b[3] for b in first), end, buf * D["adr"])
    if r and trend and (r[0] > 0) != (D["pc"] > D["ema20"]):
        return None
    return r


def prevday(D, trend=False):
    r = _breakout(D, D["ph"], D["pl"], 33300)
    if r and trend and (r[0] > 0) != (D["pc"] > D["ema20"]):
        return None
    return r


def _at(D, sec):
    return next((i for i, b in enumerate(D["bars"]) if b[0] + D["step"] >= sec), None)


def gap(D, size=0.1):
    g = D["bars"][0][1] - D["pc"]
    i = _at(D, 36900)                          # decide at 10:15
    return (1 if g > 0 else -1, i) if i is not None and abs(g) > size * D["adr"] else None


def first_hour(D, size=0.2):
    i = _at(D, 36900)
    if i is None:
        return None
    m = D["bars"][i][4] - D["pc"]
    return (1 if m > 0 else -1, i) if abs(m) > size * D["adr"] else None


def late(D, size=0.3):
    i = _at(D, 47700)                          # 13:15: go with the day so far
    if i is None:
        return None
    m = D["bars"][i][4] - D["pc"]
    return (1 if m > 0 else -1, i) if abs(m) > size * D["adr"] else None


def trend_day(D):
    i = _at(D, 36900)
    return (1 if D["pc"] > D["ema20"] else -1, i) if i is not None else None


def pullback(D):
    """Daily trend up, but NIFTY below yesterday's close at 10:15 (and the reverse)."""
    i = _at(D, 36900)
    if i is None:
        return None
    up, below = D["pc"] > D["ema20"], D["bars"][i][4] < D["pc"]
    return ((1 if up else -1), i) if up == below else None


IDEAS = {
    "orb60": lambda D: orb(D), "orb60_buf": lambda D: orb(D, buf=0.1), "orb60_trend": lambda D: orb(D, trend=True),
    "orb60_buf_trend": lambda D: orb(D, buf=0.1, trend=True), "prevday": prevday, "prevday_trend": lambda D: prevday(D, True),
    "gap": gap, "gap_big": lambda D: gap(D, 0.3), "first_hour": first_hour, "first_hour_big": lambda D: first_hour(D, 0.5),
    "late": late, "late_big": lambda D: late(D, 0.7), "trend_day": trend_day, "pullback": pullback,
}
IDEAS_5M = dict(IDEAS, orb15=lambda D: orb(D, 15), orb15_buf=lambda D: orb(D, 15, 0.1), orb15_trend=lambda D: orb(D, 15, trend=True),
                orb30=lambda D: orb(D, 30), orb30_buf=lambda D: orb(D, 30, 0.1), orb30_trend=lambda D: orb(D, 30, trend=True))


# ─── One trade ──────────────────────────────────────────────────────
def _premium(spot, atm, side, inst, t, iv):
    opt = "CE" if side > 0 else "PE"
    if inst == "itm200":
        return virtual.bs_price(spot, atm - 200 * side, t, iv, opt)
    p = virtual.bs_price(spot, atm, t, iv, opt)
    return p - virtual.bs_price(spot, atm + 200 * side, t, iv, opt) if inst == "spread200" else p


def _expiry(day, sec):
    exp = day + dt.timedelta(days=(virtual.RULES["expiry_weekday"] - day.weekday()) % 7)
    return exp + dt.timedelta(days=7) if exp == day and sec > 48600 else exp


def trade(D, side, i, stop_x):
    """Index path of one trade: (entry, exit, entry second, exit second) or None."""
    bars, step = D["bars"], D["step"]
    t_in = bars[i][0] + step
    # after 13:30 on expiry day the trade uses next week's option, so it can stay till the end of the day
    out_at = 54000 if _expiry(D["day"], t_in) == D["day"] and step <= 900 else EXIT_SEC
    if t_in >= out_at or i + 1 >= len(bars):
        return None
    entry = bars[i][4]
    stop = entry - side * stop_x * D["adr"]
    for b in bars[i + 1:]:
        if b[0] >= out_at:
            return entry, b[1], t_in, b[0]
        if (b[1] - stop) * side <= 0:
            return entry, b[1], t_in, b[0]
        if ((b[3] if side > 0 else b[2]) - stop) * side <= 0:
            return entry, stop, t_in, b[0] + step // 2
    return entry, bars[-1][4], t_in, min(bars[-1][0] + step, 55800)


def pnl(D, side, tr, inst):
    """(₹ for one lot after costs, index points)."""
    entry, exit_, s_in, s_out = tr
    atm = int(round(entry / 50) * 50)
    exp = _expiry(D["day"], s_in)
    whole = sum((D["day"] + dt.timedelta(days=k)).weekday() < 5 for k in range(1, (exp - D["day"]).days + 1))
    yr = lambda s: max((virtual.SESSION_SHARE * max(55800 - s, 0) / virtual.SESSION_S + whole) / 252, virtual.MIN_T)
    legs = 2 if inst == "spread200" else 1
    a = _premium(entry, atm, side, inst, yr(s_in), D["vix"]) + 0.5 * legs
    b = max(0.0, _premium(exit_, atm, side, inst, yr(s_out), D["vix"]) - 0.5 * legs)
    cost = legs * (virtual.RULES["brokerage_rs"] + virtual.RULES["charges_pct"] / 100 * (a + b) * NIFTY_LOT_SIZE)
    return (b - a) * NIFTY_LOT_SIZE - cost, (exit_ - entry) * side


def stats(rows):
    n = len(rows)
    if n < 5:
        return {"n": n}
    r = [x[1] for x in rows]
    p = [x[2] for x in rows]
    def tval(v):
        m = sum(v) / n
        sd = math.sqrt(sum((x - m) ** 2 for x in v) / (n - 1))
        return round(m / (sd / math.sqrt(n)), 2) if sd else 0.0
    eq = peak = dd = 0.0
    for x in r:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"n": n, "win": round(sum(x > 0 for x in r) / n * 100), "avg": round(sum(r) / n), "total": round(sum(r)),
            "t": tval(r), "pts": round(sum(p) / n, 1), "pts_t": tval(p), "max_dd": round(dd),
            "no_best3": round(sum(sorted(r)[:-3]))}


def study(data, ideas):
    cut = data[int(len(data) * TRAIN)]["day"]
    out = []
    for name, f in ideas.items():
        sig = [(D, f(D)) for D in data]
        for flip in (1, -1):
            for sx in STOPS:
                trs = [(D, s[0] * flip, trade(D, s[0] * flip, s[1], sx)) for D, s in sig if s]
                trs = [x for x in trs if x[2]]
                for inst in INSTRUMENTS:
                    rows = [(D["day"],) + pnl(D, side, tr, inst) for D, side, tr in trs]
                    out.append({"idea": name + ("" if flip > 0 else "_opposite"), "stop": sx, "inst": inst,
                                "train": stats([r for r in rows if r[0] < cut]), "test": stats([r for r in rows if r[0] >= cut])})
    by = {(c["idea"], c["inst"], c["stop"]): c for c in out}
    for c in out:
        a, b = c["train"], c["test"]
        near = [by[(c["idea"], c["inst"], s)] for s in STOPS if s != c["stop"]]
        c["pass"] = bool(a.get("t", 0) >= MIN_T and b.get("t", 0) >= MIN_T and b["n"] >= MIN_TEST_N and b["no_best3"] > 0
                         and all(x["test"].get("avg", -1) > 0 and x["train"].get("avg", -1) > 0 for x in near))
    out.sort(key=lambda c: -min(c["train"].get("t", -9), c["test"].get("t", -9)))
    return {"from": data[0]["day"].isoformat(), "split": cut.isoformat(), "to": data[-1]["day"].isoformat(), "days": len(data),
            "tried": len(out), "positive_both": sum(c["train"].get("avg", -1) > 0 and c["test"].get("avg", -1) > 0 for c in out),
            "passed": [c for c in out if c["pass"]], "top": out[:14]}


def by_situation(data):
    """The live rule (orb60 with trend, stop 0.25, 200 points in the money) in each situation, older and
    newer part. Paused only when both parts lose, in rupees and in points, with t <= -1 overall."""
    cut = data[int(len(data) * TRAIN)]["day"]
    cells, every = {}, []
    for D in data:
        s = orb(D, trend=True)
        tr = trade(D, s[0], s[1], 0.25) if s else None
        if not tr:
            continue
        first = [b for b in D["bars"] if b[0] + D["step"] <= 36900]
        row = (D["day"],) + pnl(D, s[0], tr, "itm200")
        every.append(row)
        for t in filters.plan_tags(s[0], tr[2], max(b[2] for b in first) - min(b[3] for b in first), D["adr"], D["bars"][0][1] - D["pc"],
                                   D["vix"], D["day"].weekday(), virtual.RULES["expiry_weekday"]):
            cells.setdefault(t, []).append(row)
    out = []
    for k in filters.PLAN_SITUATIONS:
        rows = cells.get(k, [])
        a, b, w = stats([r for r in rows if r[0] < cut]), stats([r for r in rows if r[0] >= cut]), stats(rows)
        enough = a["n"] >= 20 and b["n"] >= 15
        bad = enough and all(x["avg"] < 0 and x["pts"] < 0 for x in (a, b)) and w["t"] <= -1 and len(rows) <= 0.8 * len(every)
        out.append({"key": k, "n": len(rows), "avg": w.get("avg"), "t": w.get("t"), "win": w.get("win"), "old": a.get("avg"), "new": b.get("avg"),
                    "state": "paused" if bad else "on" if enough else "watch"})
    return {"all": stats(every), "from": data[0]["day"].isoformat(), "to": data[-1]["day"].isoformat(), "days": len(data), "cells": out}


def run(progress=None):
    t0 = time.time()
    say = progress or (lambda s: None)
    say("research · data")
    vix = fetch_vix()
    res = {"version": 1, "kind": "research", "created_at": config.get_ist_now().isoformat(timespec="seconds")}
    for key, interval, period, minutes, ideas in (("hourly", "60m", "729d", 60, IDEAS), ("five_min", "5m", "59d", 5, IDEAS_5M)):
        say(f"research · {key}")
        data = prepare(fetch_bars(interval, period), vix, minutes)
        res[key] = study(data, ideas) if len(data) >= 30 else {"days": len(data)}
        if key == "hourly" and len(data) >= 30:
            res["situations"] = by_situation(data)
    res["elapsed_s"] = round(time.time() - t0, 1)
    return res
