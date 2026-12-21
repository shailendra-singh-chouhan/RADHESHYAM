# GOAT PRO — Complete Project Backup (Jul 8, 2026)

> ⚠️ **Status (6 Oct 2026):** live data currently comes from **Yahoo Finance only**. Angel One (`angel_client.py`) is NOT in this repo yet — any README line below saying 'Angel One ✅ Real' is aspirational. Dead modules were removed.


This ZIP contains the **complete, fully-fixed codebase** of your GOAT PRO Institutional Trading Dashboard.

---

## 📦 All 13 files

| File | Size | Purpose |
|------|------|---------|
| `main.py` | 1.9 KB | FastAPI app entry point — lifespan startup, routes mounting |
| `config.py` | 9.1 KB | Configuration, env vars, symbols, AUTO_TRADE_ENABLED toggle |
| `angel_client.py` | 11.4 KB | Angel One API client — login, LTP, candles, options, USDINR fallback |
| `strategy.py` | 22.7 KB | All background pollers + REAL data fetchers (NSE/yfinance) + signal engine |
| `routes.py` | 8.7 KB | All API endpoints — `/api/data`, `/api/trades`, `/api/execute_trade`, etc. |
| `stocks.py` | 3.2 KB | Stock price poller (HDFC, SBI, PNB, YES, INFY) |
| `database.py` | 5.6 KB | SQLAlchemy engine + session + migrations |
| `models.py` | 2.2 KB | Trade SQLAlchemy model |
| `trading.py` | 14.1 KB | Paper trade logic — open/close, risk, auto-signal processing |
| `indicators.py` | 2.0 KB | RSI / EMA / VWAP / MACD / Supertrend calculation helpers |
| `dashboard.html` | 50.5 KB | Full 47 KB HTML/CSS/JS dashboard UI |
| `requirements.txt` | 0.3 KB | Python dependencies for Render |
| `render.yaml` | 0.7 KB | Render Blueprint config (optional) |

---

## ✅ All fixes applied (verified on Jul 8, 2026)

| # | Fix | Status |
|---|-----|--------|
| 1 | FastAPI + PostgreSQL + full dashboard code deployed | ✅ |
| 2 | HEAD 405 warning on `/` `/health` `/ping` | ✅ |
| 3 | SHORT trade PnL bug (direction-aware calculation) | ✅ |
| 4 | Full 47 KB dashboard HTML restored | ✅ |
| 5 | Angel One rate-limit handling (retry + backoff) | ✅ |
| 6 | Price poller batching (rate-limit safe) | ✅ |
| 7 | USDINR token fallback (prefix match for CDS futures) | ✅ |
| 8 | Greeks calculation (delta + vega added) | ✅ |
| 9 | AUTO_TRADE_ENABLED env-var toggle | ✅ |
| 10 | Global indices → REAL Yahoo Finance (yfinance) | ✅ |
| 11 | OI data → REAL NSE India option-chain API | ✅ |
| 12 | FII/DII activity → REAL NSE India FII/DII API | ✅ |
| 13 | Source labels in API response (transparency) | ✅ |
| 14 | Smart alerts (only fire near real max_pain) | ✅ |

---

## 🎯 What's REAL vs APPROXIMATION vs UNAVAILABLE

| Data | Source | Status |
|------|--------|--------|
| NIFTY / BankNifty / FinNifty / Sensex / Crude / Gold / Silver / Midcap / VIX | Angel One LTP | ✅ Real |
| Stocks (HDFC / SBI / PNB / YES / INFY) | Angel One LTP | ✅ Real |
| Indicators (RSI / EMA9 / EMA21 / VWAP / MACD / Supertrend) | Calculated from real candles | ✅ Real |
| Real Signal (ORB strategy with 6-point checklist) | Based on real indicators | ✅ Real |
| Active trade (paper) + Live PnL | Real entry/exit prices | ✅ Real |
| **Global Indices (Kospi / NASDAQ / Dow)** | Yahoo Finance | ✅ Real |
| **OI (Call/Put OI, PCR, Max Pain)** | NSE India option-chain API | ✅ Real |
| **FII/DII Activity** | NSE India FII/DII API | ✅ Real |
| Greeks (IV / delta / theta / gamma / vega) | Black-Scholes approximation | ⚠️ Labeled `BS_APPROX` |
| USDINR | Needs CDS segment access on Angel One | ❌ Shows 0 |

---

## 🚀 Deploy steps (if starting fresh)

1. **Extract ZIP** to a folder
2. **Create GitHub repo** named `RADHESHYAM` (or use existing)
3. **Upload all 13 files** to the repo root
4. **On Render**:
   - Create new Web Service → connect GitHub repo
   - Runtime: Python 3
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
   - Health Check Path: `/health`
5. **Environment Variables** on Render:
   - `ANGEL_API_KEY` — your Angel One API key
   - `ANGEL_CLIENT_ID` — your Angel One client ID
   - `ANGEL_MPIN` — your Angel One MPIN
   - `ANGEL_TOTP_SECRET` — your Angel One TOTP secret
   - `DATABASE_URL` — auto-injected if you link your PostgreSQL service
   - `AUTO_TRADE_ENABLED` — set to `true` only when ready (default: false)
6. **Create PostgreSQL database** on Render (named `GOAT_PRO`)
7. **Deploy** — wait 2-3 minutes
8. **Open** `https://your-service.onrender.com/` — dashboard should appear

---

## 📋 Environment Variables Reference

| Variable | Required | Purpose |
|----------|----------|---------|
| `ANGEL_API_KEY` | ✅ | Angel One SmartAPI key |
| `ANGEL_CLIENT_ID` | ✅ | Angel One client ID |
| `ANGEL_MPIN` | ✅ | Angel One MPIN |
| `ANGEL_TOTP_SECRET` | ✅ | Angel One TOTP secret |
| `DATABASE_URL` | ✅ | PostgreSQL connection string (auto from Render) |
| `AUTO_TRADE_ENABLED` | ⚠️ Optional | `true`/`false` (default: false) |
| `GAP_THRESHOLD_PERCENT` | ⚠️ Optional | Gap protector threshold (default: 0.5) |
| `PORT` | auto | Set by Render |

---

## 🎉 Project Status: COMPLETE

All bugs fixed, all fake data replaced with real sources, dashboard fully operational.

---

## 📰 Daily Brief (added 20 Dec 2026)

An educational end-of-day summary of **your own paper trades** and of **what the engine saw** — never buy/sell advice (SEBI: SaaS tool, not a signals service). Rule-based: no AI model, no API key, no new dependency.

| What | How |
|------|-----|
| Engine signal log | Every indicator cycle during market hours is stored in the new `signal_logs` table |
| Auto-save | After **15:50 IST** on weekdays (after the 15:30–15:40 closing auction, so the NIFTY close is final) the day's brief is built once and saved in `daily_briefs` (the keep-awake ping runs until 16:29 IST) |
| `GET /api/brief/today` | Saved brief, or a live preview before 15:50 (cached 2 min, not saved) |
| `GET /api/brief/YYYY-MM-DD` | Brief for any past day (saved, or built on the fly) |
| `GET /api/briefs?limit=30` | Saved briefs, newest first |
| `POST /api/brief/rebuild?day=YYYY-MM-DD` | Rebuild and save (default: today) |
| Dashboard | **📰 Daily Brief** card below the NIFTY 50 and signal cards, English / हिंदी toggle |

Contents: NIFTY / BANKNIFTY / INDIA VIX day (Yahoo daily candles), paper P&L in ₹ (points × lot 65), win rate, open trades, engine checks (LONG / SHORT / WAIT / NO_DATA), first directional signal, LONG↔SHORT flips, minutes without data, daily-loss-limit use, FII/DII (today only), day high/low and max pain. New tables are created automatically on startup; existing tables are not touched.

## Hosting

| Part | Where |
| --- | --- |
| Web service | Render, service **RADHESHYAM** (free), Auto-Deploy **On Commit** from `main` |
| Database | **Neon** free PostgreSQL (US East 1, near the Render service) — permanent, no 30-day expiry |
| `DATABASE_URL` | Set by hand in Render → Environment (never in the repo). Paste Neon's connection string as is; a `psql '...'` snippet or a `DATABASE_URL=...` line also works |
| If the database is down | The app still starts on a local SQLite file (data lasts until the next restart) |
| Keep-awake | `.github/workflows/keep-awake.yml` pings `/health` every 10 min, Mon–Fri 08:30–16:29 IST |

`GET /health` → `{"status": "ok", "db": "postgres" | "sqlite-fallback", "db_note": reason if fallback, "commit": deployed commit, "started": process start time IST}`.
GitHub turns scheduled workflows off after 60 days without commits; if keep-awake stops, enable it again under Actions.

## Virtual accounts — 1000% plan (आभासी खाते)

Five **virtual-money** accounts, one per stage of the dashboard's 1000% Capital Growth Plan
(₹10K, ₹25K, ₹60K, ₹1.5L, ₹4L starting balance, each with its stage target). They trade the GOAT PRO
engine's NIFTY signal by themselves, the way a retail trader practically can. Not real money, no broker,
`AUTO_TRADE_ENABLED` stays off; educational only.

| Rule | Value |
| --- | --- |
| Instrument | NIFTY weekly **ATM option buy** — CE on LONG, PE on SHORT, real lot size 65 |
| Option price | Black-Scholes with India VIX as volatility, time to weekly expiry (Tuesday 15:30); 0.5-point slippage each side — an estimate |
| Entry | New engine check LONG/SHORT with confidence ≥ 4, 09:30–14:45 IST, fresh candles only |
| Stop | On NIFTY: 1.5 × ATR(14) of 5-min candles (at least 10 points, no cap; the 9:15 bar with the pre-open gap is left out). At +1R → breakeven, then trails 1.5 × ATR behind the best price. No fixed target |
| Exit | Stop / trailing stop, a strong opposite signal (confidence ≥ 5/6), or 15:15 square-off (checked every 15 s) |
| Cool-down | 10 minutes after any exit before the account enters again |
| Expiry day (Tue) | Entries in the expiring contract until 13:30, closed by 15:00 (settlement VWAP window is 15:00–15:30; expiring index contracts stop at 15:30) |
| Size | Aim 1% of balance at risk; at least 1 lot when the cash allows (small balances risk more — shown on the card); never more than the cash in hand |
| Costs | ₹40 brokerage per trade + 0.1% of turnover (estimate) |
| Day limit | None: no trade cap, no daily loss stop (since run 2) |
| Not simulated yet | Multi-market / Smart Money (Month 5–6), commodity (Month 7–9) |

Tables: run 2 (from 21 Dec 2026, 11:30) in `virtual_accounts_v3` / `virtual_trades_v3`; run 1's trades stay in the `_v2` tables
and are shown on the card as history. The original `virtual_accounts` / `virtual_trades` tables (30-point version) are unused. `GET /api/virtual` returns accounts, open trades, next-trade estimate,
recent trades and rules. Set `VIRTUAL_TRADING=false` in Render to switch it off.
