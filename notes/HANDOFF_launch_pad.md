# Handoff: improving the Launch Pad (LP) signal

Context for a new working session. Read this first, then the code it points to.

## The project in one paragraph

A nightly GitHub Actions run (`.github/workflows/daily.yml`, 10pm New York) downloads
daily prices from Yahoo, merges them into BigQuery (`market_data.stock_daily_metrics`),
computes RS, builds a market-breadth dashboard and a momentum watchlist, and publishes
both to GitHub Pages (`docs/index.html`, `docs/watchlist.html`). The watchlist marks four
entry signals: **LP** (Launch Pad), **EPR** (EMA Pullback Rebound), **BF** (Bull Flag) and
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

## Findings so far (Dec 2026): the live LP rule was kept

Measured with read-only workflow modes (all on main, run them from the Actions page):

- `lp-explain` (ticker, from, to): each LP check, and the test LP2 checks, for one stock.
- `lp-study` (years, optional to = last signal day): LP and test versions vs all watchlist days,
  entry next open, chandelier stop, 20-day outcome; tables by year, regime, setup numbers.
- `lp-design` (years, optional to): new designs, each with a 5-day-low stop, under three exits.
- `rs-coverage`: RS ratings per year in `stock_daily_metrics` (present 2001–2026 on ~95% of rows).
- `portfolio-test` (no inputs): simulated $100k account, 2016 → today, against SPY buy-and-hold.

Runs and results:

1. **24 months** (`lp-study`, run 51054454054): "tight bars" versions (LP-T etc.) looked much better
   than LP (0.49R vs 0.25R). The rebuilt LP matched `watchlist_daily` 1,876/1,876.
2. **5 years 2022–2026** (51066127486): that edge came almost entirely from 2025. LP-T beat LP in
   only 2 years. Over 5 years LP (0.04R, +1.7% avg 20d) was below any watchlist day (0.11R, +2.8%).
3. **2016–2021, untouched data** (51076093894), pre-set bar "beat LP in ≥4 of 6 years":
   LP+T 2/6, LP-T 3/6 → failed. LP ≈ any watchlist day (0.22R vs 0.23R).
4. **New designs, 2016–2026** (`lp-design`, 51089003629 + 51089082748). Every design used the 5-day low
   as its stop. Pre-set bar: with exit B, beat both LP and a plain 5-day-high breakout in ≥7 of 11 years.
   - The designs tested:
     - LP-U: the owner's design. ATR% falling; ×ATR from EMA20 and from SMA50 turning up; not extended.
     - LP-B: pad plus a buy-stop breakout.
     - LP-BV: pad plus a close above the pad high on 1.5× volume.
   - Years beating both: LP-U 3, LP-B 1, LP-BV 4 → all failed.
   - The plain breakout beat LP in 7 of 11 years.
   - Exits:
     - EMA10-only (C) was the worst exit for every design.
     - Hold 20 days (A) and stop-then-EMA10-trail after +1R (B) were about level.

Conclusions:
- LP is calculated correctly.
- Entry timing within RS ≥ 92 watchlist stocks adds little: none of ~15 alternatives beat LP or
  the plain watchlist consistently.
- The watchlist filters do the work.
- The live LP was left unchanged.
- The one robust practical point is the stop: a pad-low / 5-day-low stop (risk ~7–8%) worked as well
  as the chandelier (~9–10%).
- Avoid further entry tweaks on the same data (overfitting risk).
- Older years are survivorship-biased: compare versions with each other, not absolute returns.

## Portfolio test (Dec 2026): no portfolio beat SPY

`portfolio-test` (`pipeline/portfolio_test.py`) simulates one account per entry set and sizing.

Rules (the owner's, fixed before running):
- Account: $100k, at most 10 positions, each ≤ 10% of the account. One position per stock;
  a stock can be bought again only after it is fully sold.
- Entries: highest RS first; only stocks with a 20-day average dollar volume ≥ $10M (added in the
  second run).
- Stops and exits: pad (5-day-low) stop; at +1R, breakeven and a trail on a close below EMA20.
- Earnings: no entry within 10 trading days of a report; before a report, sell half if ≥ 2R up,
  otherwise sell all.
- Costs: 0.1% per side.
- Entry sets: LP, all signals (LP/EPR/BF/PP), the 5-day-high breakout (BO), stock newly on the watchlist (NEW).
- Sizing: each entry set with regime sizing (1% / 0.5% / 0.25%) and with flat 1% risk.

Pass bar: CAGR above SPY, drawdown no deeper than SPY's, at least 7 of 11 years positive.

Results, run 51214486981, with the liquidity filter. SPY (price only) made 14.2% a year with a −33.7%
drawdown.

| Portfolio | CAGR | Max drawdown | CAGR without its biggest winner |
|---|---|---|---|
| LP regime / flat | 5.0% / 5.7% | −35% / −41% | 3.6% / 4.3% |
| ALL regime / flat | 9.1% / 13.6% | −43% / −49% | 7.1% / 11.7% |
| BO regime / flat | 10.0% / 16.2% | −30% / −47% | 8.8% / 12.4% |
| NEW regime / flat | 9.1% / 12.5% | −32% / −38% | 7.6% / 11.1% |

None passed.

- **The first run had no liquidity filter** (51115514580) and showed up to 29.7% a year. Most of that came
  from one illiquid spike, RGC in Apr 2025: about $965k of the $1.73M end value.
- **The filter removed 20–40% of signals in 2016–2024 but only 3–10% in 2025–26.** Possibly missing volume
  data in older years: a stock with no volume counts as illiquid.
- **Conclusion:** traded mechanically under these rules, the signals earned less than holding SPY, usually
  with deeper drawdowns. LP was the weakest entry set.
