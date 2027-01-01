# GOAT PRO

A paper-trading dashboard for the Indian market (NIFTY): it watches prices, lets five **virtual-money** accounts trade one fixed rule, and records honestly what happened. FastAPI on Render, PostgreSQL on Neon, one HTML page. The page has Hindi and English.

## Status (25 Dec 2026)

- **Virtual money only.** No broker is connected and no real order can be placed.
- **The trading rule is not proven.** It did not reach the pass mark in research and lost money in the 20-session replay (see "23 Dec 2026" below).
- **The rule is frozen** until it has 40 live decisions, counted from 23 Dec 2026 (`virtual.FREEZE`). `tests/test_rules.py` fails if one of its numbers changes.
- **Prices come from Yahoo Finance.** Angel One is no longer used. Open interest and FII/DII are asked from NSE's website and shown as unavailable when it does not answer.
- **Option prices and Greeks are model estimates** (Black-Scholes with India VIX), not market quotes.
- **Not for other people yet:** one owner, educational use, never buy/sell advice (see "Version 4").

The sections after "How to work" are dated notes, kept as they were written. Where two disagree, the later one holds. The July 2026 README is in [docs/history-2026-07.md](docs/history-2026-07.md), as history only.

## Files

| File | What it does |
| --- | --- |
| `main.py` | Starts the app: tables, small migrations, background threads, login guard |
| `routes.py` | The page, `/health` and the `/api/...` addresses |
| `auth.py` | Optional login with one password; read-only for everyone when none is set |
| `config.py` | Yahoo symbols, intervals, limits, market hours, holidays |
| `database.py` | Database connection, with a local SQLite file if PostgreSQL fails |
| `models.py` | Database tables |
| `strategy.py` | Fetches prices, candles, open interest and FII/DII; the older 6-check engine (recorded, not traded); the loops every 15 seconds and 3 minutes |
| `indicators.py` | RSI, EMA, VWAP, MACD, Supertrend |
| `breakout.py` | The rule the virtual accounts trade: first-hour breakout with the daily trend |
| `virtual.py` | The five virtual accounts: rules, option price estimate, deposits, freeze, change diary |
| `journal.py` | Why each virtual trade was taken and why it ended |
| `scoreboard.py` | Each indicator's record by situation, its own virtual account, the refill register |
| `filters.py` | Situation filter: pauses an indicator only where it fails |
| `moves.py` | How much of the market's moves each indicator went along with |
| `markets.py` | The accounts' rule followed on 58 markets with real prices: past test and live record |
| `weekend.py` | Special virtual trades over a long holiday |
| `simple.py` | The rule's live record for the first screen, and `/api/report` |
| `brief.py` | Daily Brief after the close |
| `replay.py` | Replay lab: past days through the live code |
| `research.py` | Signal research on up to two years of data |
| `trading.py` | The older manual paper trades and their day limit |
| `stocks.py` | Prices of five shares (HDFC, SBI, PNB, YES, INFY) |
| `dashboard.html` | The whole page |
| `tests/` | Offline tests |
| `requirements.txt`, `render.yaml` | Python packages; Render settings |
| `.github/workflows/` | `tests.yml` (tests on every push), `keep-awake.yml` (pings the server in market hours) |

## Environment variables

These are all the ones the code reads. Values are set in Render → Environment, never in the repo.

| Name | Needed | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | yes | Neon PostgreSQL connection string. Without a working one, data lasts only until the next restart |
| `APP_PASSWORD` | no | Login password, 8 characters or more. Without it the page can be read by anyone with the link, but nothing can be started or changed |
| `VIRTUAL_TRADING` | no | `false` switches the virtual accounts off (default: on) |
| `AUTO_TRADE_ENABLED` | no | Leave unset (default: off). `true` would only open the older paper trades by themselves; it sends no real orders |
| `RENDER_GIT_COMMIT` | automatic | Set by Render; shown in `/health` |

`PORT` is also set by Render and used only in the start command.

## Deploy

Render deploys by itself on every commit to `main`. For a new service (the settings are in `render.yaml`):

1. Create a PostgreSQL database on Neon.
2. Connect this repo to a Render web service. Build: `pip install -r requirements.txt`. Start: `uvicorn main:app --host 0.0.0.0 --port $PORT`. Health check: `/health`.
3. Set `DATABASE_URL` in Render → Environment, and `APP_PASSWORD` if the page should be locked.
4. Open `/health`: `db` must say `postgres`, and `commit` must be the newest one.
5. If the address is new, change it in `.github/workflows/keep-awake.yml`.

## Tests

```
pip install -r requirements.txt pytest httpx
python3 -m pytest -q tests
```

They need no network and no real database. GitHub runs them on every push and pull request.

## How to work

1. Make the change on a branch and push it.
2. Wait for the green `tests` run.
3. Merge to `main`. It goes live at once, so never push straight to `main`.

Do not change the trading rule before its 40 live decisions are complete. Write every change of behaviour into `virtual.CHANGES`.

---

## 📰 Daily Brief (added 20 Dec 2026)

> (Later changed: the card is now under Details, and Rebuild needs a login; see "Version 4".)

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

Since 22 Dec 2026 (brief `version` 2) it also has:
- **Virtual accounts** — each account's trades, wins and P&L for the day; when no paper trade was taken the headline shows the ₹10K virtual account instead of "Paper P&L ₹0 · 0 trades".
- **Engine report card** — for every LONG/SHORT check, was NIFTY on the signal's side 30 minutes later (`report`: n, right, pct, avg_pts). It grades the engine, not a trade. On 21 Dec 2026 it was 39%.
- A saved brief of today in the old format is rebuilt once in the new one.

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

## Virtual accounts (आभासी खाते)

> (Later changed: this section describes the rules of 21–22 Dec 2026. The entry signal and stop now come from `breakout.py` and the option may be up to 200 points in the money (`virtual.RULES`), without trailing or an exit on an opposite signal: see "23 Dec 2026". Trades are held to 15:25, and money is added when a balance cannot pay for one lot: see "Bank top-up". The name "1000% plan" and its targets were dropped: see "Version 4".)

Five **virtual-money** accounts, one per stage of the dashboard's 1000% Capital Growth Plan
(₹10K, ₹25K, ₹60K, ₹1.5L, ₹4L starting balance, each with its stage target). They trade the GOAT PRO
engine's NIFTY signal by themselves, the way a retail trader practically can. Not real money, no broker,
`AUTO_TRADE_ENABLED` stays off; educational only.

| Rule | Value |
| --- | --- |
| Instrument | NIFTY weekly **ATM option buy** — CE on LONG, PE on SHORT, real lot size 65 |
| Option price | Black-Scholes with India VIX as volatility, time to weekly expiry (Tuesday 15:30); 0.5-point slippage each side — an estimate |
| Entry | New engine check LONG/SHORT with confidence **≥ 5/6** (4 until 21 Dec), 09:45–14:45 IST, fresh candles only |
| No chasing | No SHORT within 0.5 × ATR of the day's low, no LONG within 0.5 × ATR of the day's high (`no_chase_atr`) — on 21 Dec the signals came after the move |
| Stop | On NIFTY: 1.5 × ATR(14) of 5-min candles (at least 10 points, no cap; the 9:15 bar and, early in the day, the 9:15 candle with the pre-open jump are always left out). At +1R → breakeven, then trails 1.5 × ATR behind the best price. No fixed target |
| Exit | Stop / trailing stop, a strong opposite signal (confidence ≥ 5/6), or 15:15 square-off (checked every 15 s) |
| Cool-down | **20 minutes** after any exit before the account enters again (10 until 21 Dec) |
| Expiry day (Tue) | Entries in the expiring contract until 13:30, closed by 15:00 (settlement VWAP window is 15:00–15:30; expiring index contracts stop at 15:30) |
| Size | Aim 1% of balance at risk; at least 1 lot when the cash allows (small balances risk more — shown on the card); never more than the cash in hand |
| Costs | ₹40 brokerage per trade + 0.1% of turnover (estimate) |
| Day limit | None: no trade cap, no daily loss stop (since run 2) |
| Not simulated yet | Multi-market / Smart Money (Month 5–6), commodity (Month 7–9) |

Tables: run 2 (from 21 Dec 2026, 11:30) in `virtual_accounts_v3` / `virtual_trades_v3`; run 1's trades stay in the `_v2` tables
and are shown on the card as history. The original `virtual_accounts` / `virtual_trades` tables (30-point version) are unused. `GET /api/virtual` returns accounts, open trades, next-trade estimate,
recent trades and rules. Set `VIRTUAL_TRADING=false` in Render to switch it off.

Every rule change is listed in `virtual.CHANGES` (shown on the card) and is tested first in the replay lab.

## Replay lab — परख-प्रयोगशाला (added 22 Dec 2026)

> (Later changed: the daily lab now replays the live rule alone, see "23 Dec 2026"; the `otm_steps: 3` candidate below was rejected, see "Review of 22 Dec 2026"; starting a run needs a login, see "Version 4".)

Why: on 21 Dec 2026 rules were changed in the middle of the day after three losing trades, without testing.
A replay later showed that change hardly helped. Now a rule goes live only after it has done better here over several days.

| What | How |
| --- | --- |
| Data | Yahoo 1-minute NIFTY candles for the last **5 full sessions** (Yahoo keeps about 7 days), that day's opening India VIX |
| Engine | `strategy.compute_real_signal()` every 3 minutes with that day's opening range — the live code, nothing copied |
| Accounts | `virtual.on_signal()` / `on_price()` (4 price checks a minute) with `rules=…, replay=True`: own in-memory database, own rule set, live accounts and dashboard untouched; every day starts from fresh balances |
| Compared | Live rules vs `replay.ALT` (role `candidate` before a change, `previous` after one) |
| Verdict | Pass only if better in total over all five accounts, the ₹10K account not worse, and (where they differ for ₹10K) worse on no more days than better |
| Report card | Per day: how often NIFTY was on the signal's side 30 minutes later |
| When | By itself once a weekday after **15:55 IST**; `POST /api/lab/run` (dashboard ▶ button) outside 9:00–15:35, at most every 15 min |
| Read | `GET /api/lab` → `{status, result, candidate}`; results kept in the `lab_runs` table (last 30) |
| Dashboard | **🔬 Replay Lab** card below the virtual accounts |

**First run (21 Dec 2026, 15–21 Dec, on the server in 142 s):** the candidate (entry 5/6, 20-min cool-down, no chasing) passed —
₹10K −₹9,652 → −₹5,422, ₹4L −₹28,327 → −₹16,738 — and went live on 22 Dec. Still a loss: the engine's report card was
34%, 43%, 44%, 63% and 40% on those days, so the next real fix is the signal itself. Without 21 Dec (the day the rules were
designed on) the ₹10K/₹25K accounts still did better, but the ₹4L account did slightly worse (−₹489 over 4 days). The ₹10K account could not pay for 1 ATM lot on 16 and 17 Dec,
so the next candidate is `otm_steps: 3` (a cheaper strike up to 3 steps out of the money when the cash is short).

Limits: option prices are Black-Scholes estimates; one price path per minute stands in for the 15-second polls; 5 days is a small sample — a pass means "worth trying", not "proven".

### Engine fixes (22 Dec 2026)
- **ORB** is now the real opening range, the first 15 minutes **9:15–9:30**. The old window (9:00–9:15) held only the single 9:15 candle in Yahoo's data, so on 21 Dec "ORB breakdown" was true all day and gave every SHORT a free point. The range is forgotten when a new day starts and is never taken from yesterday's candles before the open.
- `compute_real_signal(candles, spot, orb=…, publish=False)` lets the lab pass the day's range and keeps the dashboard's indicator panel as it is.

## Review of 22 Dec 2026 — data fixes, deep replay, overnight carry (off)

**Found that day**
- **Old price shown as the current one.** Yahoo's `fast_info.last_price` is the last row of its daily table, which can still end at the previous day: 17:40–17:49 the app held 25,562.60 (21 Dec's close) instead of 25,465.20. In market hours that could have closed a virtual trade wrongly. NIFTY and VIX now come from `get_index_quote()` with the exchange's own time, and `price_usable()` lets the virtual accounts act only on a price at most 5 minutes old (from 15:00 on, today's last price is enough to square off). The 3-minute check uses the candle's close if the polled price is more than 0.3% away from it.
- **"Open (Today)" was yesterday's close.** It was set once at server start and never again. Open, high, low and previous close are now the real ones, and the day's change is against the previous close.
- **"No data 7 times" is the normal warm-up:** the engine needs 21 one-minute candles, so until 9:36 it cannot judge. The brief now says so.
- **The day's profit was largely timing:** live, the profitable SHORT began at 11:15; the replay, with the 3-minute check on another minute, first lost on a LONG at 10:49. One day proves nothing, hence the deep replay.

**Deep replay** — `POST /api/lab/deep/run` (outside market hours, by hand), read with `GET /api/lab/deep`. About a month of 1-minute data in one continuous run (balances and open trades go on to the next day, the next open's gap included), three engine timings, four rule sets. A candidate passes only if it is better in all three timings, no account is worse by more than 1% of its start, and it is still not worse without its best week. These conditions were fixed before the first run.

**Overnight carry** — `RULES["carry"]`, **False**. When on: only a trade at least +1R in profit at 15:15, only accounts that started with ₹60K or more, 3 nights at most, never into its expiry day.

**First deep replay (25 Nov – 22 Dec 2026, 20 sessions, average of three timings) — nothing passed, no trading rule was changed:**

| Rule set | ₹10K | ₹25K | ₹60K | ₹1.5L | ₹4L |
| --- | --- | --- | --- | --- | --- |
| Live rules | −₹7,716 | −₹6,279 | −₹7,067 | −₹7,471 | −₹12,520 |
| Winners held overnight (₹60K and up) | same | same | −₹9,985 | −₹10,389 | −₹20,640 |
| Any trade in profit held overnight | same | −₹11,437 | −₹11,367 | −₹11,771 | −₹23,275 |
| Cheaper OTM strike when cash is short | −₹9,808 | −₹7,079 | same | same | same |

- Overnight carry: in one timing the held trade won (+₹7,106 per lot), in one it lost (−₹7,745), in one nothing qualified. The overnight gap averaged 70 NIFTY points (largest 159) and no stop works during it. `carry` stays False.
- `otm_steps: 3` is rejected too: the ₹10K account traded more and lost more.
- The live rules themselves lost in all five accounts in all three timings. Signals were right 51–53% of the time after 30 minutes, too little to pay for option decay and costs. The next work is the signal, not the exits.

## 23 Dec 2026 — journal, real option prices, new signal

**Data is never reset.** Balances, open and closed trades and their reasons carry on through every rule change; run 1 (21 Dec until 11:30) also stays readable. A new rule must not create new account tables. Each note says which rule set (`virtual.MODEL`) took the trade.

**Trade journal** (`journal.py`, table `virtual_trade_notes`, `GET /api/virtual/journal`, 📖 on the dashboard): what the engine saw at entry (each check, the values) and why the trade ended. Written together with the trade; the 9 decisions of 21–22 Dec were rebuilt from 1-minute candles and the signal log (`rebuilt: true`). On 21 Dec the engine's own words say "ORB breakdown confirmed" while the rebuilt check says no: that is the old ORB bug.

**Option prices** (`virtual._years_to`, `IV_FACTOR`): time is counted in trading days, and weekly volatility is 0.90 × India VIX. Checked against published closing ATM straddles for the 22 Dec expiry: 293.75 / 216 / 153.75 real, 286 / 221 / 158 model. The old calendar clock priced an expiry-day ATM option at 11:15 at less than half (22 Dec 11:15: 22.5 instead of about 49), so expiry-day profits before 23 Dec are overstated (the +₹5,880 per lot would have been about +₹4,350). Past trades were not rewritten.

**Signal research** (`research.py`, `POST /api/lab/research/run`): 252 combinations on 709 days of hourly bars and 360 on 44 days of 5-minute bars, older 60% to choose, newer 40% to check. On random prices the test passes nothing, as it should. **No idea reached the pass mark.** The most consistent was the first-hour breakout with the daily trend, stop a quarter of the average daily range, 200 points in the money: +₹522 a trade in the older part (t 1.34), +₹444 in the newer (t 1.02), 252 trades, largest fall about ₹34,000 for one lot.

**Old against new rules, 20 sessions (25 Nov – 22 Dec), realistic prices, average of three timings:**

| Rule set | Trades | ₹10K | ₹25K | ₹60K | ₹1.5L | ₹4L |
| --- | --- | --- | --- | --- | --- | --- |
| Previous 6-check engine | 65 | −₹8,551 | −₹16,991 | −₹18,365 | −₹18,365 | −₹34,986 |
| First-hour breakout (`breakout.py`) | 9 | −₹6,459 | −₹14,546 | −₹16,519 | −₹16,519 | −₹16,519 |

The new rule lost less in every account and every timing, but it lost too, and without its best week it was not better, so the formal verdict is "not passed". It is live for the virtual accounts because the previous rules did worse, not because it is proven. One lot is too big for the ₹10K and ₹25K accounts: the largest fall seen for one lot is more than either holds. The daily replay lab now compares the live rule with the previous ones (`virtual.OLD_RULES`).

**From 22 Dec 2026, evening:** the lab no longer replays the previous rules (`replay.ALT = None`); our own live record is only two days (21–22 Dec, 9 decisions), too short to compare anything. The daily lab shows the live rule alone, and `research.py` runs by itself every Friday after 16:03 to look for a better signal. It only reports; nothing goes live by itself.

## Indicators by situation, indicator accounts, refill register (22 Dec 2026, `scoreboard.py`)

> (Later changed: there are now 9 indicators, and trades are held to 15:25, not 15:15; see "Bank top-up, market calendar, honest data".)

The owner's rule: do not count days; keep records of **which indicator was used, in which situation, and what happened**. Accounts may be refilled as often as needed, but every refill goes into the register with its reason.

| Record | Table | What |
| --- | --- | --- |
| Checks | `indicator_checks` | Every 3 minutes: each of 7 indicators' own direction, the situation tags, NIFTY 30 minutes later. The past month was filled once from 1-minute candles (`rebuilt`). Checks overlap, so the counts look larger than the independent evidence is |
| Indicator accounts | `indicator_accounts`, `indicator_trades` | One ₹25,000 virtual account per indicator; only that indicator's fresh signals, 1 ATM lot, stop a quarter of the average daily range. Exit when it flips, at the stop, or 15:15 |
| Cause of each loss | `cause` | wrong direction / profit given back / time and costs |
| Refill register | `virtual_refills` | When an account cannot pay for one lot: amount, balance before, trades since the last refill, main cause, worst situation. Also used by the five plan accounts; refills are never counted as profit |

`GET /api/indicators`; 🧭 card on the dashboard. The marks: ✅ 7 or more points in the indicator's direction after 30 minutes (roughly what an ATM option trade needs to pay its costs), ⚠️ 0–7, ❌ against it, … fewer than 100 records or fewer than 5 separate sessions (on 22 Dec "big gap" rested on 2 sessions and "daily trend down" on 1).

Changes are written by date in `virtual.CHANGES` (📝 change diary on the dashboard); old entries are never deleted.

## Bank top-up, market calendar, honest data (22 Dec 2026, night)

**Money added from the user's bank** (`RULES["topup_pct"]` = 25, 50, 100; `virtual.topup`): no account is ever shut out. When the balance cannot pay for one lot, the user adds his own money, the smallest of 25 / 50 / 100% of the starting money that is enough (if even 100% is short, 1.2 times what is missing). It is a deposit, not a loan: nothing is owed, a balance cannot go below zero, and no interest applies. Each deposit is a row in `virtual_refills` with what had failed before it. Deposits are never profit; the return is measured on all money put in. Signal, stop and the 1% risk target are the same for every size. (An overdraft version was live for about an hour on 22 Dec with the market closed and was never used.)

**Market times** (rules since 7 Dec 2026; `config.market_phase`): NIFTY itself 9:15–15:30, F&O to 15:45, index contracts on their expiry day to 15:30 with settlement on the 15:00–15:30 average. Trades are now held to **15:25** (was 15:15). NIFTY, whose price drives the simulation, stops at 15:30, so later exits cannot be priced. An option expiring that day is closed at 15:00; a new trade after 13:30 that day uses next week's option (`contract_expiry`). Holidays to the end of 2027 are in `config.HOLIDAYS` (BSE notice 20261222-8); a holiday moves the expiry to the trading day before. The two-year research still exits at 15:15 (its bars are hourly).

**Removed made-up numbers:** Greeks used a fixed 15% volatility and 5 days to expiry (now India VIX and the real expiry, labelled ESTIMATE); without NSE data, Max Pain was NIFTY's rounded price and even raised alerts, and with NSE data it was the strike with the most open interest (now the real definition); FII/DII zeros were called "Live"; RSI 50 before any data; all indices and shares could show the previous day's close; COMEX dollar prices were labelled MCX; the top cards showed the unused manual trades (now the five virtual accounts). Cards that never had data (Wyckoff, ICT, Elliott, GEX, candle patterns, news, top strikes, WhatsApp steps) are gone from the page. `/api/candles?minutes=1|5|15` now feeds the chart.

**More records, no new dependency:** indicators `prevday` (beyond the previous day's high/low) and `bnf` (BankNifty clearly above/below its own day's average); all indicators are also recorded on BankNifty and Sensex (tag `sym_…`, moves scaled to NIFTY-sized points, not traded, kept out of the NIFTY figures). Yahoo sends BSE prices 15 minutes late, so a Sensex check is stored at the time of its price (`scoreboard.LATE_FEEDS`); missed sessions are completed after 16:10 (`scoreboard.fill_gaps`, marked rebuilt).

**Old quote again (22 Dec, 21:44):** Yahoo's dated quote itself was sometimes the previous day's. `get_index_quote()` now takes the 1-minute candles when an Indian quote is older than the last session, and never goes back from a newer quote to an older one. The virtual accounts were already protected by `price_usable()`.

## Situation filter (22 Dec 2026, `filters.py`)

The owner's rule: a losing indicator is not replaced. It is checked in every situation and every portfolio, and paused only in the situation where it fails. All conditions are in the docstring of `filters.py`: 100+ checks from 5+ sessions, against the indicator by 2+ points on average and in both the older and the newer half, also on BankNifty or Sensex, not contradicted by its own account, and not nearly its whole record. Time of day and kind of market are judged as a pair when there is enough evidence.

- **Proof before use:** `walk_forward()` builds each session's filter from earlier sessions only. The filter is enforced only while the stopped signals did worse than the ones let through, on at least two sessions of three and with t >= 1; otherwise it is only shown.
- **The day's filter is fixed before the day** and recording continues while paused, so a situation reopens by itself. Changes are rows in `filter_changes`.
- **The five plan accounts** share one rule (`breakout.py`), judged by situation on two years of data (`research.by_situation`, refreshed every Friday): paused when the older and the newer part both lose in rupees and points and t <= -1. The replay lab applies the same pauses.
- **First result (22 Dec 2026):** not enforced. Over the last 10 sessions the signals it would have stopped averaged +8.3 points, the ones let through +0.5: the weak spots of the first half of the month did not stay weak. The plan rule (258 trades, 709 days) had no situation that lost in both parts clearly enough.

## Version 4 (22 Dec 2026, night): after a harsh review

| Finding | Done |
| --- | --- |
| The page's big LONG/SHORT was a different engine from the one the accounts trade | One signal only. The 6-check engine is still recorded and shown as indicators under Details |
| About 40 cards, no plain answer | First screen with three answers (`simple.py`, `renderSimple`): what the rule is doing, my money and what it can lose, how right the rule was. Everything else is under Details |
| Anyone could press the server's buttons (`/docs`, open POSTs) | `auth.py`: password in `APP_PASSWORD` (Render > Environment, set by the owner). Without it the page is read-only. `/docs`, CORS and the manual trade endpoints are gone |
| "1000% plan" | Name removed. 10,000 to 10 lakh is 100 times, about 1.9% a day for a year; no rule here has shown that |
| The rule changed several times in two days | `virtual.FREEZE`: unchanged for 40 live decisions. `tests/test_rules.py` fails when a number changes |
| Tests lived outside the project | `tests/`, run by GitHub on every push |

**How to work here:** push to a branch, wait for the green `tests` run, then merge to `main` (live at once). `/health` and `/api/report` stay open for monitoring; the report holds no market prices.

**Not for other people yet.** SEBI and NSE restrict the use of market prices in education and virtual-trading platforms; legal advice comes before any second user. Option prices are model estimates until a broker's data feed is connected.

**Lock is optional (owner's decision, 22 Dec 2026):** he is the only user, so `APP_PASSWORD` is not set for now. The page can then be read by anyone with the link, but nothing can be started or changed.

## The yardstick: riding the market's moves (23 Dec 2026, `moves.py`)

The owner's target is not the percentage of money but how many of the market's moves the indicators and rules go along with. A move is a leg of at least 0.25% before the price turns back by as much. For each leg an indicator is **with** (rode half or more), **against**, or **missed** it. **Ride %** is points ridden less points against, out of all points of all legs: a coin toss gives 0, always right gives 100. Legs are found afterwards: a report card, never a signal. `GET /api/moves`; short form in `/api/report`. Also scored: all indicators together (lead of 3 or 5 votes) and the accounts' rule without its stop.

**Day by day (24 Dec 2026).** `days` in `/api/moves` (last 10 in `/api/report`) keeps every session apart: moves up and down, `[with, against, missed, ride %]` per name, main situations, and how many checks were live rather than filled in later. `reach` is the practical limit: `left` is the part of the points still to come when a move is first big enough to be seen, `follow` the ride % of simply going with the last move seen (no hindsight). An indicator is useful only if it beats `follow`.

## Special trades over a long holiday (24 Dec 2026, `weekend.py`)

Asked for by the owner. For each date in `EVENTS` the calls are fixed after the last session's close, from its last recorded check: every indicator's vote, their majority, the accounts' rule, and both sides. One virtual lot each in the at-the-money option of the coming expiry. Marked at the first price after the holiday, closed at 15:25 that day, noted once more on expiry day. Nothing can be fixed once the new session has begun. If the server slept, marks come from the recorded checks and carry `late`. One row per event in `special_events`; the accounts and the frozen rule are not touched. `GET /api/special`; without prices in `/api/report`.

## One rule, 58 markets (28 Dec 2026, `markets.py`)

Asked for by the owner: NIFTY alone gives about one trade in three days, so at the edge seen in research some 430 trades (4 to 5 years) would be needed for proof. The same rule is therefore followed on 4 indices, the 50 shares of the NIFTY 50 (list in force since 30 Sep 2026; update `NIFTY50` after an index change) and 4 commodities, with real hourly prices only: ₹1 lakh of the market itself per trade, result in % less an estimated cost, no option estimate. Sessions, stops and costs were fixed before the first result was seen and stay fixed. History (about 2.9 years) is worked out once; live counting starts on 29 Dec 2026, with the week to the expiry of 5 Jan 2027 as the owner's target. The rule passes only with t of 2 or more over the past trades and a gain live. The main history figure leaves NIFTY out, because the rule was chosen on it. Markets move together, so `t` is taken over days. `GET /api/markets`. The five accounts and the frozen rule are not touched.

## Staying awake (1 Jan 2027, `keepawake.py`)

On 1 January the free Render server was found asleep at 14:02, so it could neither record prices nor take a virtual trade. GitHub had been running the "every 10 minutes" wake-up only about twice a day. The server now visits its own `/health` every 10 minutes around market days and rests over weekends and holidays (free hours: 750 a month). It cannot wake itself: `.github/workflows/keep-awake.yml` does that on Sunday evening and early on weekdays. An outside uptime monitor on `/health` would be the surest wake-up. The trading rule is not touched.
