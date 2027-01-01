"""Settings for the daily pipeline. Change values here, not in the other files."""

# ── BigQuery ────────────────────────────────────────────────────────────
PROJECT = "project-e9d2fd10-2f46-46e8-b18"
DATASET = "market_data"

PRICE_TABLE   = f"{PROJECT}.{DATASET}.stock_daily_metrics"
PROFILE_TABLE = f"{PROJECT}.{DATASET}.company_profile"
STAGING_TABLE = f"{PROJECT}.{DATASET}.stg_upload_temp"
SPLIT_FLAGS_TABLE = f"{PROJECT}.{DATASET}.split_flags"

# ── Website output (GitHub Pages serves the docs/ folder) ───────────────
SITE_DIR = "docs"

# ── Download (Yahoo Finance) ────────────────────────────────────────────
BACKFILL_NEW_YEARS      = 15     # history downloaded for a listed ticker with no stored bars
MIN_INTERVAL            = 0.5    # seconds between any two Yahoo requests (all threads)
MAX_WORKERS             = 5
MAX_RETRIES             = 3
RETRY_PASS_PAUSE_SEC    = 45     # pause before the second pass over failed tickers
MIN_SUCCESS_RATE        = 0.97   # share of tickers with a good bar (not failed, not blank); below this nothing is uploaded or published
MARKET_CLOSE_BUFFER     = "16:30"  # New York time; a bar dated today is dropped before this
CATCHUP_SINGLE_DAYS     = 3      # up to this many missing days are asked for one day at a time
REFERENCE_TICKER        = "SPY"  # used to detect weekends / holidays
MAX_TICKER_LEN          = 8

# ── Split report (flag only, nothing is changed automatically) ──────────
SPLIT_JUMP_UP        = 1.40   # close / previous close at or above this is flagged
SPLIT_JUMP_DOWN      = 0.60   # ... at or below this is flagged
SPLIT_RESTATE_TOL    = 0.10   # re-downloaded close differs from the stored close by >10%
COMMON_SPLIT_RATIOS  = [2, 3, 4, 5, 10, 20, 1/2, 1/3, 1/4, 1/5, 1/10, 1/20, 3/2, 2/3]

# ── Delisting report ────────────────────────────────────────────────────
STALE_TRADING_DAYS = 5   # a listed ticker with no bar in the last N trading days is reported

# ── Breadth (Momentum Breadth Dashboard v2.8 settings) ──────────────────
BREADTH_EXCLUDE = ["QQQ", "SPY", "VIX", "IWM", "DIA"]   # also: any ticker whose sector is 'Index'
MA50_PERIOD  = 50
MA200_PERIOD = 200
NH_PERIOD    = 252

DISPLAY_DAYS     = 1830  # calendar days kept for the charts (5 years; the page defaults to 1Y)
WARMUP_DAYS      = 60    # fix c: extra calendar days computed, then dropped (10-day MAs, regime confirmation)
Q1_LOOKBACK_DAYS = 2300  # calendar days pulled for long windows (display + warm-up + 252-day history)

THRESHOLD_21D = 15.0
THRESHOLD_13D = 15.0

BIG_MOVE_1D        = 4.0   # 1-day pane: count stocks up / down at least this % on the day
BIG_MOVE_QUIET_PCT = 4.0   # its columns are lighter when both counts are under this % of all stocks

BULL_RATIO_65D = 1.5
BEAR_RATIO_65D = 1.0
MA50_BULL      = 55.0
MA50_BEAR      = 40.0
NET_HIGHS_BEAR = -1.0

REGIME_CONFIRM_DAYS = 3
REGIME_USE_NH_MA    = True

PARTIAL_DAY_MIN_FRAC = 0.90

CASCADE_65D_MIN = 1.5
CASCADE_13D_MAX = 0.7

LEADERS_RS_MIN          = 90
LEADERS_COHORT_DAYS     = 20
LEADERS_PRESSURE_OFF_HI = -15.0

FILTER_RET_65D   = 25.0
FILTER_RS        = LEADERS_RS_MIN
FILTER_VOL_RATIO = 1.0

SECTOR_STRONG   = 40
SECTOR_MODERATE = 15

NET_HIGHS_MA_PERIOD   = 10
NH_52W_HIGH_PROXIMITY = 0.995
NH_52W_LOW_PROXIMITY  = 1.005

assert Q1_LOOKBACK_DAYS - (DISPLAY_DAYS + WARMUP_DAYS) >= int(NH_PERIOD * 1.45) + 10, \
    "Q1_LOOKBACK_DAYS too short for a full NH_PERIOD history before the first computed day"

# ── Watchlist (Combined Watchlist script settings) ──────────────────────
WL_QUERY_DAYS        = 1000  # calendar days pulled from BigQuery
WL_COMPUTE_MONTHS    = 24
WL_DISPLAY_MONTHS    = 6
WL_HISTORY_MONTHS    = 24           # historical watchlist (date picker) look-back
RS_THRESHOLD         = 92
RS_HORIZON           = "standard"   # "standard" = rs_rating | "3m" = rs_rating_3m
RS_LINE_BENCHMARK    = "SPY"
SECTOR_EXCLUSION     = ""           # e.g. "Biotechnology" (matched against industry); blank = none
ATR_PERIOD           = 14
ATR_MULTIPLIER       = 3
CHANDELIER_LOOKBACK  = 22
ATR_PCT_MIN          = 3.0
DOLLAR_VOL_DAYS      = 20           # average dollar volume = mean of close x volume over this many trading days
DOLLAR_VOL_MIN       = 8_000_000    # below this a stock is left off the watchlist
DOLLAR_VOL_CAUTION   = 20_000_000   # below this the page shows it in amber
SWEETSPOT_LOOKBACK   = 63      # green bands: ATR multiple and ATR % both in their lowest quarter of this many days (quiet, not a buy signal)
EARNINGS_TIMEOUT_SEC = 20           # per ticker

# Launch Pad
LP_LOOKBACK_DAYS      = 5
LP_EMA_SPREAD_MAX     = 3.0
LP_REQUIRE_UPTREND    = True
LP_ATR_RELATIVE_MAX   = 1.15
LP_MIN_PRIOR_MOVE     = 15.0
LP_ATR_DIST_EMA20_MAX = 2.0
LP_ATR_PCT_MIN        = 4.0    # ATR% range on the signal day (the list itself starts at ATR_PCT_MIN)
LP_ATR_PCT_MAX        = 6.5

# EMA Pullback Rebound
EPR_RSI_DIP_THRESHOLD = 53.0
EPR_EMA20_NEAR_PCT    = 2.0
EPR_MAX_RED_BAR_DROP  = 9.0
EPR_EMA50_SLOPE_BARS  = 3
EPR_COOLDOWN_BARS     = 10

# Bull Flag
BF_PARABOLIC_ATR_MIN  = 5.0
BF_PARABOLIC_RSI_MIN  = 80.0
BF_PARABOLIC_DIST_MIN = 100.0
BF_LOOKBACK_BARS      = 10
BF_EMA20_NEAR_PCT     = 2.0
BF_COOLDOWN_BARS      = 10

# Pocket Pivot
PP_DOWN_VOL_LOOKBACK = 10
PP_EMA20_ATR_DIST    = 2.0
PP_NEAR_HIGH_PCT     = 15.0
PP_MAX_ATR_EXTENSION = 2.0
PP_COOLDOWN_BARS     = 5
PP_REQUIRE_UPTREND   = True

# Reload (called HILL in the owner's Colab Script 2B; settings are fixed, see notes/HANDOFF_launch_pad.md)
RLD_LOOKBACK_BARS = 20     # the 5-day average of (close - EMA20) / ATR topped within this many bars...
RLD_MIN_DIP       = 0.5    # ...and then fell at least this much
RLD_MAX_ATR_EMA20 = 1.9    # close at most this many ATRs above EMA20
RLD_MIN_ATR_SMA50 = 0.1    # close at least this many ATRs above SMA50
RLD_ATR_PCT_MIN   = 4.0
RLD_ATR_PCT_MAX   = 6.5

# EMA10 stop: the line on the watchlist chart = EMA_PCT in the owner's Script 2B, but it
# never moves down. It follows LP and RLD trades.
STOP_EMA10_PCT      = 5.0    # line = highest EMA10 since the buy, minus this %...
STOP_EMA10_BIG_PCT  = 3.0    # ...or this % on days the close is at least STOP_BIG_GAIN_PCT above the buy
STOP_BIG_GAIN_PCT   = 20.0
STOP_CONFIRM_DAYS   = 2      # closes in a row below the line -> sell at the next open
STOP_CRASH_PCT      = 8.0    # once up STOP_BIG_GAIN_PCT: one close this % below the line is enough
STOP_GAP_SKIP_PCT   = 5.0    # no trade if the next open is more than this % below the signal day's open

# ── Group strength (Sectors & Groups page; groups = company_profile.specialty) ──
GROUP_MIN_STOCKS   = 8     # smaller groups are left out: one stock would swing the result
GROUP_PASS_PCT     = 60    # a share at or above this % passes
GROUP_COMPARE_DAYS = 10    # trading days back for the arrow and the earlier label

# ── Momentum 50 (page Momentum 50; rules are in pipeline/momentum.py and rotation_test.py) ──
M50_FIRST_PICK_DAY = "2026-12-31"   # the first list: held from the first trading day of January 2027
