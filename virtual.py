"""
GOAT PRO — Virtual accounts (आभासी खाते): one rule, five sizes of account

Five virtual-money accounts, one per stage of the plan on the dashboard
(₹10K, ₹25K, ₹60K, ₹1.5L, ₹4L). Each one trades the GOAT PRO engine's NIFTY
signal by itself, the way a retail trader practically can. The money is NOT
real: no broker, no order, AUTO_TRADE is not used (it stays off). Nothing here
is advice to buy or sell anything — it is an experiment to see, honestly, how
the engine would have done.

Practical model (v2):
  * Instrument: NIFTY weekly ATM option BUY — CE on a LONG signal, PE on SHORT.
    Real lot size (65). Buying needs the full premium in cash, and the most that
    can be lost is the premium — this is what small accounts can actually do.
  * Option price: Black-Scholes with India VIX as volatility, time to the
    weekly expiry (Tuesday 15:30 IST). An estimate — real premiums differ a
    little (skew, bid/ask). Slippage 0.5 premium point on each side.
  * Stop: on NIFTY itself, 1.5 × ATR(14) of 5-minute candles (no upper cap,
    10 points at least). The 9:15–9:20 bar is left out of the ATR once there
    are enough bars: it carries the pre-open gap and would inflate the stop.
    At +1R the stop moves to entry (breakeven); after that it trails
    1.5 × ATR behind the best NIFTY price. No fixed target — winners run.
  * Exit: stop / trailing stop, a STRONG opposite engine signal (confidence
    >= 5 of 6), or 15:15 square-off. A weak flip (4/6) no longer closes a trade —
    on 21 Dec 2026 such flips caused 3 whipsaw losses in every account.
  * Cool-down: after any exit, an account waits 20 minutes before a new entry
    (10 until 21 Dec 2026).
  * Expiry day (NIFTY weekly expiry, Tuesday): new trades in the expiring
    contract only until 13:30 ("expiry scalping"), and it is closed by 15:00 —
    before the 15:00–15:30 window whose VWAP sets the final settlement, and
    because expiring index contracts stop trading at 15:30 (non-expiring ones
    trade till 15:45 since 7 Dec 2026).
  * Size: aim to risk 1% of the balance; at least 1 lot when the cash allows
    (with a small balance 1 lot is more than 1% — the card shows the real %).
    Never more than the cash in hand (₹80 kept back for charges).
  * Costs: ₹40 brokerage per trade + 0.1% of turnover (taxes/charges, estimate).
  * Entries 09:45–14:45 on a new engine check with confidence >= 5 of 6 (4 until
    21 Dec 2026),
    fresh candles only (no trades on holidays / stale data). No cap on the
    number of trades and no daily loss stop: only the cool-down spaces them.
    No SHORT within 0.5 x ATR of the day's low (no LONG near the high,
    no_chase_atr): on 21 Dec 2026 the signals came after the move.
  * Every rule change is listed in CHANGES and tested first in the replay lab
    (replay.py), which runs this same code over the last 5 days with its own
    rule set and database (on_signal / on_price with rules=..., replay=True).
  * Run 2 (from 21 Dec 2026, 11:30): fresh balances in virtual_*_v3. Run 1's
    trades stay in virtual_*_v2 and are shown as history.
"""

import contextlib
import datetime as dt
import logging
import math
import os
import threading

from sqlalchemy import text

import config
from config import IST, NIFTY_LOT_SIZE
import journal
from models import Refill, VirtualAccount, VirtualNote, VirtualTrade

logger = logging.getLogger(__name__)

ENABLED = os.getenv("VIRTUAL_TRADING", "true").lower() != "false"

RULES = {
    "instrument": "NIFTY weekly ATM option buy (CE on LONG, PE on SHORT)",
    "lot_size": NIFTY_LOT_SIZE,
    "risk_pct": 1.0,            # aim; at least 1 lot when cash allows
    "cash_buffer_rs": 80.0,
    "atr_period": 14,
    "atr_minutes": 5,
    "sl_atr_mult": 1.5,
    "sl_min_pts": 10.0,
    "sl_max_pts": None,         # no cap — the ATR decides
    "atr_skip_open_bar": True,
    "breakeven_at_r": None,     # no trailing: hold to the square-off (1.0 until 22 Dec)
    "trail_atr_mult": 1.5,
    "max_losses_per_day": None, # no daily loss stop
    "engine": "breakout60",     # 23 Dec 2026: breakout.py (was "checks6", the 6-check minute engine)
    "min_confidence": 5,        # 22 Dec 2026 (was 4 = MIN_SIGNAL_CONFIDENCE): passed the 5-day replay
    "reverse_min_confidence": 7,   # 7 = never close on an opposite signal (one signal a day now)
    "cooldown_min": 20,         # 22 Dec 2026 (was 10)
    "no_chase_atr": None,       # not used by breakout60 (0.5 until 22 Dec) — 22 Dec 2026: no SHORT within 0.5 x ATR of the day's low (no LONG near the high); None = off
    "otm_steps": 0,             # too little cash for 1 ATM lot: try up to this many 50-pt OTM strikes (0 = ATM only)
    "itm_steps": 4,             # up to 4 x 50 pts in the money (loses less to time) if it costs at most half the balance
    "entry_from": "09:45",      # 22 Dec 2026: after 9:30 the early ATR still carried the opening jump (a 105-pt stop on 21 Dec)
    "entry_until": "14:45",
    "square_off": "15:25",      # 22 Dec 2026 (was 15:15): NIFTY trades till 15:30, its options till 15:45
    "topup_pct": [25, 50, 100],  # money short for one lot: the user adds this % of the starting money from his own bank
    "expiry_entry_until": "13:30",
    "expiry_exit": "15:00",
    # Overnight carry — OFF. Tested in the deep replay (replay.run_deep) before any use.
    "carry": False,
    "carry_min_r": 1.0,         # only a trade at least this many R in profit at the square-off
    "carry_min_start": 60000,   # only accounts that started with this much (1 lot is too big a risk below)
    "carry_max_nights": 3,
    "brokerage_rs": 40.0,
    "charges_pct": 0.1,
    "slippage_pts": 0.5,
    "expiry_weekday": 1,        # Tuesday (NIFTY weekly expiry). ⚠ change here if NSE moves it
    "rate_pct": 6.5,
    "default_iv": 13.0,         # used only if India VIX is missing
}

# The rules that were live on 22 Dec 2026, for comparison in the replay lab.
OLD_RULES = {"engine": "checks6", "reverse_min_confidence": 5, "no_chase_atr": 0.5, "breakeven_at_r": 1.0, "itm_steps": 0}

# Five sizes of account, to see how the same rule treats each. (Until 22 Dec 2026 they were called months of a
# "1000% plan"; 10,000 to 10 lakh is 100 times, about 1.9% every single day for a year. No rule here has shown that.)
PROFILES = [{"key": k, "stage": label, "start": start} for k, label, start in (
    ("m1", "₹10K", 10000), ("m3", "₹25K", 25000), ("m5", "₹60K", 60000), ("m7", "₹1.5L", 150000), ("m10", "₹4L", 400000))]
PROFILE = {p["key"]: p for p in PROFILES}

MODEL = "v6-breakout60"
# The trading rule is not touched until it has this many live decisions; otherwise there is never a
# record of any one rule. tests/test_rules.py fails if RULES or breakout.py's numbers change.
FREEZE = {"since": "2026-12-23", "decisions": 40}
# बदलाव की डायरी: every change, newest day first, dated by the day it was made. Shown on the dashboard.
# Add to today's entry (or a new one on top) with every change; never delete old entries.
CHANGES = [
    {"date": "2027-01-01", "items": [
        {"hi": "गड़बड़ी मिली: दोपहर 2:02 पर सर्वर सोया हुआ था। सोता सर्वर भाव दर्ज नहीं करता और आभासी सौदा भी नहीं ले सकता। उसे जगाने वाला GitHub का काम हर 10 मिनट की जगह दिन में केवल करीब दो बार चल रहा था", "en": "Fault found: at 14:02 the server was asleep. A sleeping server records no prices and can take no virtual trade. The GitHub job meant to wake it ran only about twice a day instead of every 10 minutes"},
        {"hi": "सुधार: सर्वर बाज़ार वाले दिनों के आसपास हर 10 मिनट में ख़ुद को जगाए रखता है, और GitHub उसे बाज़ार खुलने से पहले कई अलग समय पर जगाता है", "en": "Fixed: around market days the server now keeps itself awake every 10 minutes, and GitHub wakes it at several separate times before the market opens"},
        {"hi": "नींद से आज कोई सौदा नहीं छूटा: 12:15 पर रेंज ऊपर टूटी, पर बड़ा रुझान नीचे का था, इसलिए नियम वैसे भी सौदा नहीं लेता। पर 2:02 से पहले की जाँचें दर्ज नहीं हुईं, इसलिए आज का रिकॉर्ड अधूरा है। पाँचों खातों के सौदे का नियम नहीं बदला", "en": "No trade was lost to this today: the range broke upward at 12:15 against a falling daily trend, so the rule would not have traded anyway. But the checks before 14:02 were not recorded, so the record of today is incomplete. The trading rule of the five accounts did not change"},
    ]},
    {"date": "2026-12-31", "items": [
        {"hi": "आज देखा: 7 चालें (4 ऊपर, 3 नीचे), बार-बार पलटने वाला दिन; NIFTY 25,309.90 पर बंद (+231.25)। BankNifty का साथ सबसे आगे (15%, 3 साथ, 3 उल्टी, 1 छूटी); VWAP सबसे पीछे (-13%); RSI ने सातों छोड़ीं। एक दिन का नतीजा सबूत नहीं है", "en": "Seen today: 7 moves (4 up, 3 down), a choppy day; NIFTY closed at 25,309.90 (+231.25). BankNifty agreement did best (15%, 3 with, 3 against, 1 missed); VWAP did worst (-13%); RSI missed all seven. One day is not proof"},
        {"hi": "नियम ने कोई सौदा नहीं लिया: 1:15 पर रेंज ऊपर टूटी, पर बड़ा रुझान नीचे का था। बाज़ार उसके बाद और ऊपर गया", "en": "The rule took no trade: the range broke upward at 13:15 against a falling daily trend. The market went on rising"},
        {"hi": "कुल रिकॉर्ड (26 दिन, 92 चालें): BankNifty का साथ सबसे ऊपर, पर साथ केवल 6% (t 1.3; 2 से कम, इसलिए संयोग हो सकता है)", "en": "Whole record (26 sessions, 92 moves): BankNifty agreement leads, but with a ride of only 6% (t 1.3; below 2, so it may be chance)"},
        {"hi": "58 बाज़ारों पर वही नियम: आज 14 सौदे बंद, 21% फ़ायदे में, कुल -₹5,028 (आभासी)। 29 दिसंबर से 81 सौदे, t 0.52", "en": "The same rule on 58 markets: 14 trades closed today, 21% gained, ₹5,028 lost in all (virtual). 81 trades since 29 December, t 0.52"},
        {"hi": "कोड और पाँचों खातों के सौदे का नियम नहीं बदला", "en": "Neither the code nor the trading rule of the five accounts changed"},
    ]},
    {"date": "2026-12-30", "items": [
        {"hi": "आज देखा: 4 चालें (2 ऊपर, 2 नीचे), एक दिशा वाला दिन। MACD 3 चालों के साथ चला (1 उल्टी); EMA का साथ सबसे ज़्यादा रहा (58%, 2 साथ, 2 छूटीं); कल का हाई-लो सबसे पीछे (-9%)। नियम 1 के साथ चला, 2 उल्टी, 1 छूटी। एक दिन का नतीजा सबूत नहीं है", "en": "Seen today: 4 moves (2 up, 2 down), a trending day. MACD went along with 3 (1 against); EMA had the best ride (58%, 2 with, 2 missed); the previous day's high/low did worst (-9%). The rule went along with 1, against 2, missed 1. One day is not proof"},
        {"hi": "29 दिसंबर को देखा (एक्सपायरी का दिन): 3 चालें (1 ऊपर, 2 नीचे)। BankNifty का साथ और VWAP 2-2 चालों के साथ चले (1-1 उल्टी); Supertrend, RSI और MACD ने तीनों छोड़ीं; नियम 1 साथ, 1 उल्टी, 1 छूटी", "en": "Seen on 29 December (expiry day): 3 moves (1 up, 2 down). BankNifty agreement and VWAP went along with 2 each (1 against each); Supertrend, RSI and MACD missed all three; the rule 1 with, 1 against, 1 missed"},
        {"hi": "कुल रिकॉर्ड (25 दिन, 85 चालें): RSI और BankNifty का साथ सबसे ऊपर, पर साथ केवल 6% (t 1.2 और 1.1; 2 से कम, इसलिए संयोग हो सकता है)", "en": "Whole record (25 sessions, 85 moves): RSI and BankNifty agreement lead, but with a ride of only 6% (t 1.2 and 1.1; below 2, so it may be chance)"},
        {"hi": "रोज़ की जाँच का हफ़्ता पूरा। कोड और पाँचों खातों के सौदे का नियम नहीं बदला", "en": "The week of daily checks is complete. Neither the code nor the trading rule of the five accounts changed"},
    ]},
    {"date": "2026-12-28", "items": [
        {"hi": "ख़ास सौदे के नतीजे के साथ अब समय लिखा है: सुबह का भाव अभी का भाव न समझा जाए", "en": "The special trade's result now shows its time, so the morning price is not taken for the current one"},
        {"hi": "Sensex की जाँचें फिर दर्ज होने लगीं: Yahoo से Sensex का भाव 15 मिनट देर से आता है, इसलिए हर जाँच पुरानी मानकर छोड़ी जा रही थी। अब वह अपने भाव के असली समय पर दर्ज होती है", "en": "Sensex checks are recorded again: Yahoo sends Sensex prices 15 minutes late, so every check was dropped as old. Each is now recorded at the real time of its price"},
        {"hi": "BankNifty या Sensex के जिस दिन की जाँचें छूटी हों, वे शाम 4:10 के बाद उसी दिन के भाव से भरी जाती हैं और 'बाद में बनी' गिनी जाती हैं, लाइव नहीं", "en": "Checks missed on BankNifty or Sensex are filled after 16:10 from that day's prices and counted as rebuilt, not live"},
        {"hi": "नया: वही एक नियम अब 15 बाज़ारों पर (4 इंडेक्स, 7 शेयर, 4 कमोडिटी), केवल असली भाव से, हर सौदा ₹1 लाख का। पुराने डेटा पर एक बार परख, और 29 दिसंबर से लाइव गिनती। पाँचों खातों से अलग", "en": "New: the same rule on 15 markets (4 indices, 7 shares, 4 commodities), real prices only, ₹1 lakh a trade. Tested once on past data, counted live from 29 December. Apart from the five accounts"},
        {"hi": "उन 15 बाज़ारों की जगह अब 58: NIFTY 50 के पूरे 50 शेयर, 4 इंडेक्स, 4 कमोडिटी। लक्ष्य 60 दिन नहीं, 29 दिसंबर से 5 जनवरी की एक्सपायरी तक का हफ़्ता। नियम तभी पास जब पुराने सौदों में साफ़ बढ़त हो और लाइव में भी फ़ायदा", "en": "58 markets instead of those 15: all 50 shares of the NIFTY 50, 4 indices, 4 commodities. The target is the week from 29 December to the expiry of 5 January, not 60 days. The rule passes only with a clear edge in past trades and a gain live"},
        {"hi": "आज देखा: 3 चालें (2 ऊपर, 1 नीचे), बिना दिशा वाला दिन। Supertrend 2 चालों के साथ चला (1 उल्टी); RSI का साथ सबसे ज़्यादा रहा (43%, 1 चाल साथ, 2 छूटीं); VWAP और कल का हाई-लो सबसे उल्टे (-25%)। नियम ने तीनों चालें छोड़ीं: रेंज ऊपर टूटी, पर बड़ा रुझान उल्टा था। एक दिन का नतीजा सबूत नहीं है", "en": "Seen today: 3 moves (2 up, 1 down), a choppy day. Supertrend went along with 2 (1 against); RSI had the best ride (43%, 1 with, 2 missed); VWAP and the previous day's high/low did worst (-25%). The rule missed all three: the range broke upward against the daily trend. One day is not proof"},
        {"hi": "छुट्टी वाले ख़ास सौदे का नतीजा: सोमवार को खुलते समय भाव 69 अंक नीचे था, 3:25 पर 81 अंक ऊपर। नीचे की ओर वाले 9 पक्ष सुबह सही और बंद होते समय ग़लत रहे; केवल MACD आख़िर में सही रहा", "en": "Result of the special holiday trade: 69 points down at Monday's open, 81 points up at 15:25. The 9 calls for a fall were right in the morning and wrong at the close; only MACD was right in the end"},
        {"hi": "पाँचों खातों के सौदे का नियम नहीं बदला", "en": "The trading rule of the five accounts did not change"},
    ]},
    {"date": "2026-12-24", "items": [
        {"hi": "हर दिन का अलग हिसाब: किस तारीख़ को कितनी चालें आईं, कौन साथ चला, कौन उल्टा गया, और कितनी जाँचें लाइव हुईं (पहले नया दिन शुरू होते ही पिछला दिन रिपोर्ट से हट जाता था)", "en": "A record for every day: how many moves, who went along, who went against, and how many checks were live (the previous day used to drop out of the report as soon as a new one began)"},
        {"hi": "व्यावहारिक सीमा दिखाई: चाल पहचान में आने के बाद कितना हिस्सा बचता है, और बस पिछली चाल की ओर चलने से कितना साथ मिलता। इंडिकेटर को इसी से तुलना करके देखें", "en": "The practical limit is shown: how much of a move is left once it can be seen, and what simply going with the last move would have given. Indicators are to be compared with that"},
        {"hi": "ख़ास सौदा (आभासी): 25 से 27 दिसंबर की छुट्टी के पार, सोमवार 28 दिसंबर की चाल के लिए, 29 दिसंबर की एक्सपायरी में। हर इंडिकेटर, सबका बहुमत, खातों का नियम और दोनों ओर (CE + PE), 1-1 लॉट। छुट्टी से पहले तय, सोमवार को खुलते ही जाँच, 3:25 पर बंद। पाँचों खातों से अलग", "en": "Special trade (virtual): over the 25 to 27 December holiday, for Monday the 28th's move, in the 29 December expiry. Every indicator, their majority, the accounts' rule and both sides (CE + PE), 1 lot each. Fixed before the holiday, checked at Monday's open, closed at 15:25. Apart from the five accounts"},
        {"hi": "आज देखा: 3 चालें (1 ऊपर, 2 नीचे)। कल का हाई-लो, पहले 15 मिनट की रेंज और VWAP 2-2 चालों के साथ चले; MACD सबसे उल्टा रहा (साथ -65%)। एक दिन का नतीजा सबूत नहीं है", "en": "Seen today: 3 moves (1 up, 2 down). Previous day's high/low, the opening range and VWAP went along with 2 each; MACD did worst (ride -65%). One day is not proof"},
        {"hi": "रिकॉर्ड की गिनती सुधारी: रिपोर्ट में आज की लाइव जाँचें 230 दिख रही थीं, क्योंकि BankNifty और Sensex की जाँचें भी जुड़ जाती थीं। NIFTY की असली गिनती 115 है; अब हर इंडेक्स की गिनती अलग दिखती है", "en": "Count corrected: the report showed 230 live checks today because those on BankNifty and Sensex were added in. NIFTY's own count is 115; each index is now counted apart"},
        {"hi": "पाँचों खातों के सौदे का नियम नहीं बदला", "en": "The trading rule of the five accounts did not change"},
    ]},
    {"date": "2026-12-23", "items": [
        {"hi": "मुख्य पैमाना बदला: पैसे का % नहीं, बल्कि बाज़ार की कितनी चालों के साथ हर इंडिकेटर और नियम चला (साथ, उल्टा, छूटी, और साथ %)", "en": "New main yardstick: not the percentage of money but how many of the market's moves each indicator and rule went along with (with, against, missed, ride %)"},
        {"hi": "पहली स्क्रीन पर अब चालें सबसे ऊपर; पैसा और नियम का सबूत विस्तार में", "en": "Moves come first on the first screen; money and proof are under Details"},
    ]},
    {"date": "2026-12-22", "items": [
        {"hi": "नई सरल पहली स्क्रीन: नियम अभी क्या कर रहा है, मेरा पैसा, नियम कितना सही; बाक़ी सब विस्तार में", "en": "New simple first screen: what the rule is doing, my money, how right the rule was; the rest under Details"},
        {"hi": "एक ही संकेत: पुराना बड़ा LONG/SHORT हटाया, क्योंकि खाते उस पर नहीं चलते", "en": "One signal only: the old big LONG/SHORT is gone, the accounts do not trade it"},
        {"hi": "ताला (लॉगिन) जोड़ा; हाथ वाले पुराने सौदे के खुले बटन हटाए", "en": "Login lock added; the open manual-trade endpoints removed"},
        {"hi": "1000% नाम हटाया: ₹10K से ₹10L 100 गुना है, और कोई नियम यह साबित नहीं कर पाया", "en": "The 1000% name is gone: 10K to 10 lakh is 100 times, and no rule has shown that"},
        {"hi": "सौदे का नियम 40 लाइव फ़ैसलों तक नहीं बदलेगा; कोड की जाँचें प्रोजेक्ट में जोड़ीं", "en": "The trading rule stays unchanged for 40 live decisions; the code's tests are now in the project"},
        {"hi": "नया संकेत: पहले घंटे (9:15–10:15) की रेंज टूटे और बड़ा रुझान भी उसी ओर हो, तभी सौदा; दिन में ज़्यादा से ज़्यादा एक। 709 दिन की परख में सबसे टिकाऊ, पर अभी पक्का नहीं",
         "en": "New signal: a trade only when the first hour's range (9:15–10:15) breaks in the direction of the daily trend, one a day at most. The steadiest over 709 days, but not proven"},
        {"hi": "स्टॉप अब रोज़ की औसत चाल का चौथाई, ट्रेलिंग नहीं, 3:15 तक रखना", "en": "Stop is a quarter of the average daily range, no trailing, held to 15:15"},
        {"hi": "ऑप्शन के अनुमानित भाव असली बाज़ार के पास लाए (एक्सपायरी के दिन पहले आधे से भी कम मानते थे)", "en": "Estimated option prices brought close to real ones (expiry-day options used to be priced at less than half)"},
        {"hi": "NIFTY का पुराना (पिछले दिन का) भाव आने की गड़बड़ी ठीक; ओपन, हाई, लो और पिछला बंद भाव अब असली", "en": "Fixed the previous day's NIFTY price showing up; open, high, low and previous close are now the real ones"},
        {"hi": "सौदों की डायरी शुरू: हर सौदा क्यों लिया, क्यों बंद हुआ", "en": "Trade journal started: why each trade was taken and why it ended"},
        {"hi": "परख में फ़ेल, इसलिए चालू नहीं किए: सौदा रात भर रोकना, छोटे खाते के लिए सस्ता (OTM) ऑप्शन", "en": "Tested and rejected: holding trades overnight, a cheaper OTM option for small accounts"},
        {"hi": "हर इंडिकेटर का अलग आभासी खाता (₹25,000), हर परिस्थिति में उसका रिकॉर्ड, और रिफिल रजिस्टर: पैसा कब डाला और क्या फ़ेल हुआ था",
         "en": "A separate virtual account (₹25,000) for every indicator, its record in every situation, and a refill register: when money was added and what had failed"},
        {"hi": "पैसा कम पड़े तो यूज़र अपने बैंक से जोड़ता है (उधार नहीं): शुरुआती पैसे का 25%, 50% या 100%, जितने में 1 लॉट आ जाए; हर बार रजिस्टर में, और यह पैसा मुनाफ़े में नहीं गिना जाता", "en": "When money runs short the user adds his own from his bank (not a loan): 25%, 50% or 100% of the starting money, whichever pays for 1 lot; each time in the register, never counted as profit"},
        {"hi": "बाज़ार के सही समय: सौदा अब 3:25 तक (पहले 3:15); एक्सपायरी के दिन 1:30 के बाद भी सौदा, पर अगले हफ़्ते के ऑप्शन में; 2027 तक की छुट्टियाँ और छुट्टी से खिसकी एक्सपायरी शामिल", "en": "Correct market times: trades held till 15:25 (was 15:15); on expiry day new trades after 13:30 too, in next week's option; holidays to the end of 2027 and expiries moved by them"},
        {"hi": "बनावटी आँकड़े हटाए: हर समय 15% IV, बिना डेटा का Max Pain और उसके अलर्ट, 0 को 'Live' FII/DII बताना, शुरुआती RSI 50; जो अभी बना ही नहीं, वे खाने छिपाए", "en": "Removed made-up numbers: fixed 15% IV, Max Pain without data and its alerts, zero FII/DII called Live, default RSI 50; cards that were never built are hidden"},
        {"hi": "परिस्थिति-फ़िल्टर: इंडिकेटर बदला नहीं जाता, हर परिस्थिति, तीनों इंडेक्स और उसके खाते में जाँचकर केवल कमज़ोर परिस्थिति पहचानी जाती है। रोक तभी लगती है जब पिछले दिनों की परख में उससे फ़ायदा दिखे; 22 दिसंबर को परख में फ़ायदा नहीं दिखा, इसलिए रोक अभी लागू नहीं", "en": "Situation filter: an indicator is never replaced; it is checked in every situation, on three indices and in its account, and only the weak situation is marked. It is paused only while a test on past sessions shows a gain; on 22 Dec the test showed none, so no pause is in force"},
        {"hi": "2 नए इंडिकेटर (कल का हाई-लो, BankNifty का साथ) और BankNifty व Sensex पर भी इंडिकेटर का रिकॉर्ड", "en": "2 new indicators (previous day's high/low, BankNifty agreement) and indicator records on BankNifty and Sensex too"},
        {"hi": "हर शुक्रवार करीब 2 साल के डेटा पर बेहतर संकेत की अपने-आप खोज", "en": "Automatic search for a better signal every Friday on about two years of data"}]},
    {"date": "2026-12-21", "items": [
        {"hi": "सुबह की रेंज (ORB) अब 9:15–9:30 की असली रेंज से; सुबह की उछाल वाली कैंडल स्टॉप के हिसाब से बाहर", "en": "Opening range now the real 9:15–9:30; the opening jump candle left out of the stop"},
        {"hi": "प्रवेश 9:45 से और 5/6 जाँच पर; हर सौदे के बाद 20 मिनट ठहराव", "en": "Entries from 9:45 at 5/6 checks; 20-minute pause after each trade"},
        {"hi": "11:30 पर आभासी खाते नए सिरे से शुरू (पहला प्रयोग इतिहास में सुरक्षित)", "en": "Virtual accounts restarted at 11:30 (the first run is kept as history)"}]},
]

REASONS = {
    "sl": {"hi": "स्टॉप-लॉस", "en": "stop-loss"},
    "trail": {"hi": "ट्रेलिंग स्टॉप", "en": "trailing stop"},
    "reverse": {"hi": "उल्टा संकेत", "en": "opposite signal"},
    "time": {"hi": "दिन के अंत में बंद", "en": "end-of-day square-off"},
    "stale": {"hi": "पिछले दिन का सौदा", "en": "carried from earlier day"},
    "expiry": {"hi": "एक्सपायरी दिन 3:00 पर बंद", "en": "expiry-day exit at 3:00"},
}
DAY_STOPS = {
    "losses": {"hi": "आज 3 हार — आज के सौदे बंद", "en": "3 losses today — done for the day"},
}
NOTES = {
    "cash": {"hi": "1 लॉट के लिए पैसा कम", "en": "not enough cash for 1 lot"},
}
DISCLAIMER = {
    "hi": "आभासी पैसा — असली नहीं। ऑप्शन के भाव अनुमानित (Black-Scholes + India VIX)। GOAT PRO engine के संकेतों पर अपने-आप paper सौदे; शैक्षिक प्रयोग, किसी शेयर या ऑप्शन को ख़रीदने या बेचने की सलाह नहीं।",
    "en": "Virtual money — not real. Option prices are estimates (Black-Scholes + India VIX). Paper trades taken automatically on the GOAT PRO engine's signals; an educational experiment, not advice to buy or sell any security or option.",
}

_lock = threading.Lock()
_last = {"atr": None, "vix": None, "spot": None, "at": None}   # latest market view, for the page
# Option clock (since 23 Dec 2026). Volatility happens mostly while the market is open, so time is
# counted in trading days: a session is SESSION_SHARE of a day's variance, the night before it the
# rest; 252 days a year. The old calendar clock priced an expiry-day ATM option at 11:15 at less
# than half of this. Checked against real closing ATM straddles for the 22 Dec 2026 expiry:
# 17 Dec 293.75, 18 Dec 216, 21 Dec 153.75 -> this model 284, 221, 158 (calendar clock 339, 288, 145).
SESSION_SHARE = 0.75
SESSION_S = 375 * 60
IV_FACTOR = 0.90            # weekly ATM volatility against India VIX (a 30-day figure), from the same prices
MIN_T = 15 * 60 / SESSION_S * SESSION_SHARE / 252


def _hm(text):
    h, m = text.split(":")
    return dt.time(int(h), int(m))


ENTRY_FROM, ENTRY_UNTIL, SQUARE_OFF = _hm(RULES["entry_from"]), _hm(RULES["entry_until"]), _hm(RULES["square_off"])
EXPIRY_ENTRY_UNTIL, EXPIRY_EXIT = _hm(RULES["expiry_entry_until"]), _hm(RULES["expiry_exit"])


# ─── Pricing helpers ────────────────────────────────────────────────
def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(spot, strike, t_years, iv_pct, opt, R=None):
    """Black-Scholes price of a European NIFTY option (no dividends)."""
    R = R or RULES
    s = max(float(iv_pct or R["default_iv"]) * IV_FACTOR, 1.0) / 100
    t = max(t_years, MIN_T)
    r = R["rate_pct"] / 100
    d1 = (math.log(spot / strike) + (r + 0.5 * s * s) * t) / (s * math.sqrt(t))
    d2 = d1 - s * math.sqrt(t)
    if opt == "CE":
        return spot * _ncdf(d1) - strike * math.exp(-r * t) * _ncdf(d2)
    return strike * math.exp(-r * t) * _ncdf(-d2) - spot * _ncdf(-d1)


def next_expiry(now, R=None):
    """Date of this week's / next week's NIFTY weekly expiry (15:30 IST)."""
    R = R or RULES
    d = now.date() + dt.timedelta(days=(R["expiry_weekday"] - now.weekday()) % 7)
    while True:
        e = d
        while not config.is_trading_day(e):
            e -= dt.timedelta(days=1)           # a holiday moves the expiry to the trading day before
        if e > now.date() or (e == now.date() and now.time() < dt.time(15, 30)):
            return e
        d += dt.timedelta(days=7)


def contract_expiry(now, R=None):
    """The contract a NEW trade uses: from expiry_entry_until on expiry day, next week's, which
    trades on normally (till 15:45), instead of the one that is about to be settled."""
    e = next_expiry(now, R)
    if e == now.date() and now.time() >= _hm((R or RULES)["expiry_entry_until"]):
        return next_expiry(now + dt.timedelta(days=1), R)
    return e


def _trading_day(d):
    return config.is_trading_day(d)


def _years_to(expiry, now):
    """Time to expiry in years of trading time (see SESSION_SHARE)."""
    d, left = now.date(), 0.0
    if _trading_day(d):
        sec = now.hour * 3600 + now.minute * 60 + now.second - 33300
        left = SESSION_SHARE * min(max(1 - sec / SESSION_S, 0.0), 1.0)
    while d < expiry:
        d += dt.timedelta(days=1)
        left += _trading_day(d)
    return max(left / 252, MIN_T)


def atr_points(candles, period=None, minutes=None, R=None):
    """ATR of NIFTY on N-minute bars built from 1-minute candles
    [(seconds_since_midnight, o, h, l, c), ...]. None if too little data."""
    R = R or RULES
    period = period or R["atr_period"]
    minutes = minutes or R["atr_minutes"]
    if not candles or len(candles) < 5:
        return None
    bars = {}
    for sec, o, h, l, c in candles:
        b = int(sec) // (minutes * 60)
        if b not in bars:
            bars[b] = [o, h, l, c]
        else:
            x = bars[b]
            x[1], x[2], x[3] = max(x[1], h), min(x[2], l), c
    keys = sorted(bars)
    if len(keys) > 3:
        keys = keys[:-1]                    # drop the bar still forming
    open_bucket = (9 * 3600 + 15 * 60) // (minutes * 60)
    if R.get("atr_skip_open_bar") and keys and keys[0] == open_bucket:
        keys = keys[1:]                     # 9:15 bar carries the pre-open gap (always left out)
    seq = [bars[k] for k in keys]
    if len(seq) >= 3:
        trs, prev = [], None
        for o, h, l, c in seq:
            trs.append(h - l if prev is None else max(h - l, abs(h - prev), abs(l - prev)))
            prev = c
        last = trs[-period:]
        return round(sum(last) / len(last), 2)
    # early in the day: 1-minute ATR scaled to 5 minutes, without the 9:15 candle
    # (it carries the pre-open jump — 130 pts on 21 Dec 2026 — and inflated the stop)
    early = [x for x in candles if x[0] // 60 != (9 * 60 + 15)] if R.get("atr_skip_open_bar") else list(candles)
    if len(early) < 3:
        early = list(candles)
    trs, prev = [], None
    for sec, o, h, l, c in early[-period:]:
        trs.append(h - l if prev is None else max(h - l, abs(h - prev), abs(l - prev)))
        prev = c
    return round(sum(trs) / len(trs) * math.sqrt(minutes), 2)


def _utc(ts):
    return ts.astimezone(dt.timezone.utc)


def _ist_day(ts):
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(IST).date()


def _charges(premium_in, premium_out, qty, R=None):
    R = R or RULES
    return R["brokerage_rs"] + R["charges_pct"] / 100 * (premium_in + premium_out) * qty


def plan_trade(equity, direction, spot, atr, vix, now, R=None, stop_pts=None):
    """Work out one practical trade, or (None, reason). ATM strike; with otm_steps set and
    too little cash for 1 ATM lot, the nearest cheaper out-of-the-money strike (50-pt steps)
    that 1 lot fits into — what a small account can actually buy."""
    R = R or RULES
    opt = "CE" if direction == "LONG" else "PE"
    atm = int(round(spot / 50) * 50)
    expiry = contract_expiry(now, R)
    t = _years_to(expiry, now)
    iv = float(vix) if vix and vix > 0 else R["default_iv"]
    r_pts = max(stop_pts or R["sl_atr_mult"] * atr, R["sl_min_pts"])
    if R["sl_max_pts"]:
        r_pts = min(r_pts, R["sl_max_pts"])
    stop = spot - r_pts if direction == "LONG" else spot + r_pts
    slip = R["slippage_pts"]
    lot = NIFTY_LOT_SIZE
    for k in range(-int(R.get("itm_steps") or 0), int(R.get("otm_steps") or 0) + 1):
        strike = atm + 50 * k if direction == "LONG" else atm - 50 * k
        premium = round(bs_price(spot, strike, t, iv, opt, R) + slip, 2)
        if k < 0 and premium * lot > 0.5 * equity:
            continue                               # in the money only when it leaves half the balance free
        lots_cash = int((equity - R["cash_buffer_rs"]) // (premium * lot * (1 + R["charges_pct"] / 100)))
        if lots_cash >= 1:
            break
    else:
        return None, "cash"
    prem_stop = max(0.05, bs_price(stop, strike, max(t - MIN_T, MIN_T), iv, opt, R) - slip)
    loss_per_lot = (premium - prem_stop) * lot + R["charges_pct"] / 100 * (premium + prem_stop) * lot
    budget = equity * R["risk_pct"] / 100 - R["brokerage_rs"]
    lots_risk = int(budget // loss_per_lot) if budget > 0 and loss_per_lot > 0 else 0
    lots = max(1, min(lots_risk, lots_cash))
    risk_rs = round(lots * loss_per_lot + R["brokerage_rs"], 2)
    return {"opt": opt, "strike": strike, "expiry": expiry, "iv": round(iv, 2), "atr": round(atr, 2),
            "risk_pts": round(r_pts, 2), "stop": round(stop, 2), "premium": premium, "lots": lots,
            "qty": lots * lot, "risk_rs": risk_rs, "otm": k > 0, "itm": -50 * k if k < 0 else 0,
            "need": round(lots * premium * lot * (1 + R["charges_pct"] / 100) + R["cash_buffer_rs"], 2),
            "risk_pct": round(risk_rs / equity * 100, 2) if equity > 0 else None}, None


def topup(equity, start, need):
    """(₹ to add from the user's own bank, % of the starting money; 0 = other amount). The smallest
    step that pays for one lot; if even 100% is short, 1.2 times what is missing."""
    if equity >= need:
        return 0.0, 0
    for pct in RULES["topup_pct"]:
        if equity + start * pct / 100 >= need:
            return round(start * pct / 100, 2), pct
    return round((need - equity) * 1.2, 2), 0


def _atm_cost(direction, spot, vix, now, R):
    """Cash one ATM lot needs."""
    p = bs_price(spot, int(round(spot / 50) * 50), _years_to(contract_expiry(now, R), now), vix, "CE" if direction == "LONG" else "PE", R)
    return (p + R["slippage_pts"]) * NIFTY_LOT_SIZE * (1 + R["charges_pct"] / 100) + R["cash_buffer_rs"]


def premium_now(trade, spot, vix, now, R=None):
    t = _years_to(trade.expiry, now)
    iv = float(vix) if vix and vix > 0 else trade.iv
    return max(0.05, bs_price(spot, trade.strike, t, iv, trade.opt_type, R))


# ─── Accounts ───────────────────────────────────────────────────────
def ensure_accounts(db):
    have = {a.key for a in db.query(VirtualAccount).all()}
    added = False
    for p in PROFILES:
        if p["key"] not in have:
            db.add(VirtualAccount(key=p["key"], start_capital=float(p["start"]), equity=float(p["start"]),
                                  peak_equity=float(p["start"]), max_drawdown_pct=0.0, day_trades=0, day_losses=0))
            added = True
    if added:
        db.commit()


def _roll_day(acc, today):
    if acc.day != today:
        acc.day = today
        acc.day_start_equity = acc.equity
        acc.day_trades = 0
        acc.day_losses = 0
        acc.day_stop = None


def _close(acc, trade, spot, vix, now, reason, R=None):
    R = R or RULES
    exit_prem = max(0.05, premium_now(trade, spot, vix, now, R) - R["slippage_pts"])
    cost = round(_charges(trade.entry_premium, exit_prem, trade.qty, R), 2)
    pnl = round((exit_prem - trade.entry_premium) * trade.qty - cost, 2)
    trade.exit_index = round(spot, 2)
    trade.exit_premium = round(exit_prem, 2)
    trade.exit_ts = _utc(now)
    trade.exit_reason = reason
    trade.cost_rs = cost
    trade.pnl_rs = pnl
    trade.status = "CLOSED"
    acc.equity = round(acc.equity + pnl, 2)
    if acc.equity > acc.peak_equity:
        acc.peak_equity = acc.equity
    dd = (acc.peak_equity - acc.equity) / acc.peak_equity * 100 if acc.peak_equity else 0
    acc.max_drawdown_pct = round(max(acc.max_drawdown_pct or 0, dd), 2)
    acc.last_exit = _utc(now)
    if pnl < 0 and _ist_day(trade.entry_ts) == acc.day:
        acc.day_losses = (acc.day_losses or 0) + 1
        if R["max_losses_per_day"] and acc.day_losses >= R["max_losses_per_day"]:
            acc.day_stop = "losses"


def _fresh(last_candle_seconds, now):
    """Candles are today's and recent (holidays / a stuck feed give old ones)."""
    if last_candle_seconds is None:
        return False
    now_s = now.hour * 3600 + now.minute * 60 + now.second
    return now_s - 600 <= last_candle_seconds <= now_s + 120


def _aware(ts):
    if ts is None:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)


def _cooling(acc, now, R=None):
    """True while the account is inside its cool-down after the last exit."""
    last = _aware(acc.last_exit)
    return bool(last and (now - last).total_seconds() < (R or RULES)["cooldown_min"] * 60)


def _times(R):
    return (_hm(R["entry_from"]), _hm(R["entry_until"]), _hm(R["square_off"]),
            _hm(R["expiry_entry_until"]), _hm(R["expiry_exit"]))


def chasing(direction, spot, candles, atr, R=None):
    """True for a SHORT right at the day's low (a LONG right at the high), within
    no_chase_atr x ATR. On 21 Dec 2026 SHORT signals came, on average, at 18% of the
    day's range — after the fall — and the bounce hit the stops."""
    k = (R or RULES).get("no_chase_atr")
    if not k or not candles or not atr:
        return False
    if direction == "SHORT":
        return spot - min(c[3] for c in candles) < k * atr
    return max(c[2] for c in candles) - spot < k * atr


def may_carry(acc, trade, spot, now, R=None):
    """May this trade stay open overnight? Only in profit by carry_min_r x R, in a big enough
    account, for carry_max_nights at most, and never into its own expiry day (a weekend is one
    night). The stop cannot work overnight: a gap is filled at the next open's price."""
    R = R or RULES
    if not R.get("carry") or acc.start_capital < R["carry_min_start"]:
        return False
    gain = spot - trade.entry_index if trade.direction == "LONG" else trade.entry_index - spot
    if gain < R["carry_min_r"] * trade.risk_pts:
        return False
    nxt = now.date() + dt.timedelta(days=1)
    while not _trading_day(nxt):
        nxt += dt.timedelta(days=1)
    first, nights = _ist_day(trade.entry_ts), 1
    d = first
    while d < now.date():
        d += dt.timedelta(days=1)
        nights += d.weekday() < 5
    return nxt < trade.expiry and nights <= R["carry_max_nights"]


# ─── Called by the engine ───────────────────────────────────────────
def set_status(status, stop_pts=None):
    """What the live rule is waiting for, in words (shown on the page)."""
    _last.update(status=status, stop_pts=stop_pts)


def on_signal(db_session_factory, signal: dict, spot: float, candles=None, vix=None, now=None,
              rules=None, replay=False):
    """A new engine check (every 3 min): close on an opposite signal, open new trades.
    rules / replay=True are for the replay lab: its own rule set and database, no lock
    shared with the live accounts, and the dashboard's market view is left alone."""
    if not db_session_factory or not spot or spot <= 0 or not (ENABLED or replay):
        return
    R = rules or RULES
    now = now or config.get_ist_now()
    atr = atr_points(candles, R=R) if candles else None
    if atr and not replay:
        _last.update(atr=atr, vix=vix, spot=spot, at=now.isoformat(timespec="seconds"))
    if now.weekday() >= 5:
        return
    entry_from, entry_until, _, _, _ = _times(R)
    sig = str((signal or {}).get("signal", "WAIT"))
    conf = int((signal or {}).get("confidence", 0) or 0)
    strong = sig in ("LONG", "SHORT") and conf >= R["min_confidence"]
    reverse = sig in ("LONG", "SHORT") and conf >= max(R["min_confidence"], R["reverse_min_confidence"])
    last_s = candles[-1][0] if candles else None
    until = entry_until                        # on expiry day after 13:30 the next week's contract is used
    can_enter = bool(strong and atr and entry_from <= now.time() <= until and _fresh(last_s, now)
                     and not chasing(sig, spot, candles, atr, R))
    with (contextlib.nullcontext() if replay else _lock):
        db = db_session_factory()
        try:
            ensure_accounts(db)
            opens = {t.account_key: t for t in db.query(VirtualTrade).filter(VirtualTrade.status == "OPEN").all()}
            for acc in db.query(VirtualAccount).all():
                if acc.key not in PROFILE:
                    continue
                _roll_day(acc, now.date())
                t = opens.get(acc.key)
                if t and reverse and t.direction != sig:
                    _close(acc, t, spot, vix, now, "reverse", R)
                    t = None
                if t is not None or not can_enter or acc.day_stop or _cooling(acc, now, R):
                    continue
                plan, why = plan_trade(acc.equity, sig, spot, atr, vix, now, R, signal.get("stop_pts"))
                if plan is None and why == "cash" and not replay:
                    # the user adds money from his bank; the register says how much and what had failed
                    import scoreboard
                    scoreboard.refill_plan_account(db, acc, _atm_cost(sig, spot, vix, now, R), now)
                    plan, why = plan_trade(acc.equity, sig, spot, atr, vix, now, R, signal.get("stop_pts"))
                if plan is None:
                    acc.note = why
                    continue
                acc.note = None
                trade = VirtualTrade(
                    account_key=acc.key, direction=sig, opt_type=plan["opt"], strike=plan["strike"],
                    expiry=plan["expiry"], lots=plan["lots"], qty=plan["qty"], iv=plan["iv"], atr=plan["atr"],
                    risk_pts=plan["risk_pts"], entry_index=round(spot, 2), entry_premium=plan["premium"],
                    stop_index=plan["stop"], best_index=round(spot, 2), risk_rs=plan["risk_rs"],
                    entry_ts=_utc(now), status="OPEN")
                db.add(trade)
                if not replay:                     # the journal: why this trade was taken
                    db.flush()
                    db.add(VirtualNote(run=2, trade_id=trade.id, payload=journal.payload(signal, MODEL)))
                acc.day_trades = (acc.day_trades or 0) + 1
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Virtual: signal step error: {e}")
        finally:
            db.close()


def on_price(db_session_factory, spot: float, vix=None, now=None, rules=None, replay=False):
    """Every price poll (15 s): move stops (breakeven, ATR trail), stop-outs, end-of-day square-off."""
    if not db_session_factory or not spot or spot <= 0 or not (ENABLED or replay):
        return
    R = rules or RULES
    now = now or config.get_ist_now()
    _, _, square_off, _, expiry_exit = _times(R)
    with (contextlib.nullcontext() if replay else _lock):
        db = db_session_factory()
        try:
            opens = db.query(VirtualTrade).filter(VirtualTrade.status == "OPEN").all()
            if not opens:
                return
            accs = {a.key: a for a in db.query(VirtualAccount).all()}
            for t in opens:
                acc = accs.get(t.account_key)
                if acc is None:
                    continue
                if _ist_day(t.entry_ts) != now.date() and not (R.get("carry") and now.date() < t.expiry):
                    _close(acc, t, spot, vix, now, "stale", R)
                    continue
                if t.expiry == now.date() and now.time() >= expiry_exit:
                    _close(acc, t, spot, vix, now, "expiry", R)
                    continue
                if now.time() >= square_off and not may_carry(acc, t, spot, now, R):
                    _close(acc, t, spot, vix, now, "time", R)
                    continue
                long = t.direction == "LONG"
                t.best_index = max(t.best_index, spot) if long else min(t.best_index, spot)
                fav = (t.best_index - t.entry_index) if long else (t.entry_index - t.best_index)
                if R["breakeven_at_r"] is not None and fav >= R["breakeven_at_r"] * t.risk_pts:
                    trail = t.best_index - R["trail_atr_mult"] * t.atr if long else t.best_index + R["trail_atr_mult"] * t.atr
                    if long:
                        t.stop_index = round(max(t.stop_index, t.entry_index, trail), 2)
                    else:
                        t.stop_index = round(min(t.stop_index, t.entry_index, trail), 2)
                hit = spot <= t.stop_index if long else spot >= t.stop_index
                if hit:
                    moved = t.stop_index >= t.entry_index if long else t.stop_index <= t.entry_index
                    _close(acc, t, spot, vix, now, "trail" if moved else "sl", R)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Virtual: price step error: {e}")
        finally:
            db.close()


# ─── For the page ───────────────────────────────────────────────────
def _fmt_ts(ts):
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(IST).strftime("%d %b %H:%M")


def _previous_run(db):
    """Run 1 (21 Dec 2026, until 11:30) kept as history in the v2 tables, read-only."""
    try:
        accs = {r[0]: (float(r[1]), float(r[2])) for r in db.execute(text(
            "SELECT key, start_capital, equity FROM virtual_accounts_v2"))}
        stats = {r[0]: (int(r[1]), int(r[2] or 0)) for r in db.execute(text(
            "SELECT account_key, COUNT(*), SUM(CASE WHEN pnl_rs > 0 THEN 1 ELSE 0 END) "
            "FROM virtual_trades_v2 WHERE status = 'CLOSED' GROUP BY account_key"))}
    except Exception:
        db.rollback()
        return None
    if not accs:
        return None
    out = []
    for p in PROFILES:
        if p["key"] in accs:
            start, eq = accs[p["key"]]
            n, w = stats.get(p["key"], (0, 0))
            out.append({"key": p["key"], "stage": p["stage"], "start": start, "equity": round(eq, 2),
                        "return_pct": round((eq - start) / start * 100, 2) if start else 0, "trades": n, "wins": w})
    return {"label": {"hi": "पहला प्रयोग (21 दिसं, 11:30 तक)", "en": "Run 1 (21 Dec, until 11:30)"}, "accounts": out}


def _next_session(now):
    d = now.date()
    if config.is_trading_day(d) and now.time() < dt.time(9, 15):
        return d
    d += dt.timedelta(days=1)
    while not config.is_trading_day(d):
        d += dt.timedelta(days=1)
    return d


def summary(db, spot: float = 0, vix=None, now=None):
    import simple
    now = now or config.get_ist_now()
    ensure_accounts(db)
    today = now.date()
    accs = {a.key: a for a in db.query(VirtualAccount).all()}
    trades = db.query(VirtualTrade).order_by(VirtualTrade.id.desc()).all()
    atr = _last.get("atr")
    stop_pts = _last.get("stop_pts")
    if spot and not stop_pts:
        import breakout
        try:
            c = breakout.today_context(now)
            stop_pts = round(breakout.STOP_ADR * c["adr"], 2) if c else None
        except Exception as e:
            logger.error(f"Virtual: context error: {e}")
    refilled = {}
    for r in db.query(Refill).filter(Refill.kind == "plan").all():
        x = refilled.setdefault(r.account_key, [0, 0.0])
        x[0] += 1
        x[1] += r.amount
    out = []
    for p in PROFILES:
        a = accs.get(p["key"])
        if a is None:
            continue
        mine = [t for t in trades if t.account_key == p["key"]]
        closed = [t for t in mine if t.status == "CLOSED"]
        wins = sum(1 for t in closed if (t.pnl_rs or 0) > 0)
        today_closed = [t for t in closed if _ist_day(t.entry_ts) == today]
        o = next((t for t in mine if t.status == "OPEN"), None)
        live = None
        if o:
            lp = premium_now(o, spot, vix, now) if spot else None
            live = {"name": f"NIFTY {o.strike} {o.opt_type}", "expiry": o.expiry.isoformat(), "direction": o.direction,
                    "lots": o.lots, "qty": o.qty, "entry_premium": o.entry_premium,
                    "live_premium": round(lp, 2) if lp else None, "entry_index": o.entry_index,
                    "stop_index": o.stop_index,
                    "trailing": (o.stop_index >= o.entry_index) if o.direction == "LONG" else (o.stop_index <= o.entry_index),
                    "risk_rs": o.risk_rs,
                    "live_pnl_rs": round((lp - o.entry_premium) * o.qty - _charges(o.entry_premium, lp, o.qty), 2) if lp else None}
        est = None
        n_add, added = refilled.get(p["key"], [0, 0.0])
        if spot and (atr or stop_pts):
            add = topup(a.equity, a.start_capital, _atm_cost("LONG", spot, vix, now, RULES))[0]
            plan, why = plan_trade(a.equity + add, "LONG", spot, atr or 0, vix, now, stop_pts=stop_pts)
            est = ({"lots": plan["lots"], "premium": plan["premium"], "risk_rs": plan["risk_rs"], "risk_pct": plan["risk_pct"],
                    "need": plan["need"], "itm": plan["itm"], "add_rs": add}
                   if plan else {"lots": 0, "why": NOTES.get(why)})
        stop = a.day_stop if a.day == today else None
        out.append({
            "key": p["key"], "stage": p["stage"], "start": p["start"], "equity": round(a.equity, 2),
            "refills": n_add, "refilled_rs": round(added, 2), "invested_rs": round(p["start"] + added, 2),
            "profit_rs": round(a.equity - added - p["start"], 2),              # money added is never profit
            "return_pct": round((a.equity - added - p["start"]) / (p["start"] + added) * 100, 2),   # on all own money put in
            "best_rs": round(max((t.pnl_rs or 0 for t in closed), default=0), 2),      # the page shows the result without it
            "trades": len(closed), "wins": wins,
            "win_rate": round(wins / len(closed) * 100, 1) if closed else None,
            "today_pnl_rs": round(sum(t.pnl_rs or 0 for t in today_closed), 2),
            "today_trades": len([t for t in mine if _ist_day(t.entry_ts) == today]),
            "today_losses": a.day_losses if a.day == today else 0,
            "max_drawdown_pct": a.max_drawdown_pct or 0,
            "day_stop": stop, "day_stop_text": DAY_STOPS.get(stop) if stop else None,
            "note_text": NOTES.get(a.note) if a.note else None,
            "cooldown_until": ((_aware(a.last_exit) + dt.timedelta(minutes=RULES["cooldown_min"])).astimezone(IST).strftime("%H:%M")
                               if _cooling(a, now) else None),
            "next": est, "open": live,
        })
    recent = [{"key": t.account_key, "stage": PROFILE.get(t.account_key, {}).get("stage", t.account_key),
               "direction": t.direction, "name": f"NIFTY {t.strike} {t.opt_type}", "lots": t.lots,
               "entry_premium": t.entry_premium, "exit_premium": t.exit_premium, "status": t.status,
               "pnl_rs": t.pnl_rs, "reason": REASONS.get(t.exit_reason) if t.exit_reason else None,
               "entry_time": _fmt_ts(t.entry_ts)} for t in trades[:12]]
    return {"enabled": ENABLED, "model": MODEL, "run": 2, "previous_run": _previous_run(db),
            "rules": RULES, "changes": CHANGES, "lot_size": NIFTY_LOT_SIZE,
            "market": {"spot": spot or None, "vix": vix, "atr": atr, "expiry": next_expiry(now).isoformat(), "status": _last.get("status"), "phase": config.market_phase(now), "next_session": _next_session(now).isoformat()},
            "proof": simple.proof(db), "accounts": out, "recent": recent, "disclaimer": DISCLAIMER,
            "as_of": now.isoformat(timespec="seconds")}
