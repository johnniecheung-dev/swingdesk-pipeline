# Handoff: improving the Launch Pad (LP) signal

Context for a new working session. Read this first, then the code it points to.

## The project in one paragraph

A nightly GitHub Actions run (`.github/workflows/daily.yml`, 10pm New York) downloads
daily prices from Yahoo, merges them into BigQuery (`market_data.stock_daily_metrics`),
computes RS, builds a market-breadth dashboard and a momentum watchlist, and publishes
both to GitHub Pages (`docs/index.html`, `docs/watchlist.html`). The watchlist marks four
entry signals: **LP** (Launch Pad), **EPR** (EMA Pullback Reclaim), **BF** (Bull Flag) and
**PP** (Pocket Pivot).

## Where LP lives

- Rule: `pipeline/watchlist.py` → `_lp(df)`.
- Settings: `pipeline/config.py`, the `# Launch Pad` block:
  `LP_LOOKBACK_DAYS 5`, `LP_EMA_SPREAD_MAX 3.0`, `LP_REQUIRE_UPTREND True`,
  `LP_ATR_RELATIVE_MAX 1.15`, `LP_MIN_PRIOR_MOVE 15.0`, `LP_ATR_DIST_EMA20_MAX 2.0`.
- A signal fires on the first day `_lp` turns True (`new_launch_pad`).
- `pipeline/history.py` reuses `_lp` to rebuild 24 months of watchlists.

Current LP conditions (all must hold on the day):

1. EMA50 rising (one-day slope > 0).
2. Prior move: 60-day high/low range ≥ 15%.
3. Price: close ≥ EMA20 on at least 4 of the last 5 days, today included, and never more
   than 2 ATR from EMA20 in those 5 days.
4. Volatility compression: ATR% ≤ 1.15 × its prior 20-day average on at least 3 of the
   previous 4 days.
5. EMA10/EMA20 spread ≤ 3% of price on at least 4 of the last 5 days.

The watchlist itself only includes stocks with RS ≥ 92 and ATR% ≥ 3.5, minus Index sector.

## Data available for measuring signal quality

- `market_data.watchlist_daily`: about 500 trading days (24 months) of daily watchlists,
  one row per stock per day, with `signal` / `signal_today`, indicators, sector, industry
  and the next earnings date. `source` is `backfill` (rebuilt) or `live` (nightly).
- `market_data.stock_daily_metrics`: 10+ years of daily prices (delisted tickers kept),
  with `rs_rating`, `rs_rating_3m`, `days_of_history`. Partitioned by month on `date`.
- `market_data.historical_earnings`: past and upcoming earnings dates.
- `market_data.company_profile`: sector, industry, `delisted`.
- Breadth regime per day can be recomputed with `pipeline/breadth.py`.

## Important constraints

- **This cloud container cannot reach BigQuery or Yahoo.** Any measurement on real data
  must run in GitHub Actions (keyless Workload Identity Federation; service account has
  BigQuery Job User, Data Editor and Read Session User). Add a new `workflow_dispatch`
  mode for that, and print results to the run's Summary page.
  `gh` works here through the REST API only (`gh api -X POST .../dispatches`), and
  `gh run view <id> --log` works; artifact downloads do not.
- **Ask the owner before starting any workflow run** and before pushing changes that
  affect the nightly run.
- Keep BigQuery use small (free tier, 1 TB/month); filter on `date`.
- Offline tests: `tests/test_offline.py`; run them before pushing.
- Don't add libraries that need new Google permissions without checking first.

## Suggested first step

Measure the current LP before changing it: for each LP signal in `watchlist_daily`,
forward returns at 5, 10 and 20 days, max favourable / adverse move, hit rate vs. the
chandelier stop, and breakdowns by market regime, sector, earnings proximity, and each
condition's margin. Compare against all watchlist days without a signal as a baseline.
Then propose rule changes and show before/after on the same 24 months, watching for
over-fitting (hold out the most recent 6 months).
