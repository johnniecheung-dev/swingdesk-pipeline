# Handoff: improving the Launch Pad (LP) signal

Context for a new working session. Read this first, then the code it points to.

**Status (23 Dec 2026): the LP work is finished. The owner decided to keep the live LP rule as it is
and not to tweak it further.**

**Update (26 Dec 2026): the LP base is now 10.0% a year, max drawdown −30.2%.** The Colab script had no
ATR% minimum; it now has the watchlist's 3.5. New exits and pausing after losses were tested and failed.
See "26 Dec 2026: ATR% fix, exit tests and pausing" at the end; it replaces the older numbers.

**RS rotation (26 Dec 2026):** top 50 returned more than top 30 but missed its drawdown rule. See the last section.

**Earlier update (25 Dec 2026): the LP base is now 10.5% a year, not 12.2%** (earnings dates and duplicate
tickers fixed). EPR was tested as a strategy and closed. See "25 Dec 2026: clean LP base, EPR and
market filters" at the end; it replaces the older numbers.

## The project in one paragraph

A nightly GitHub Actions run (`.github/workflows/daily.yml`, 9:15pm New York) downloads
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

The watchlist itself only includes stocks with RS ≥ 92 and ATR% ≥ 3.0, minus Index sector.
(ATR% minimum lowered from 3.5 on 28 Dec 2026 at the owner's request; all tests in this note used 3.5 or no
minimum. Watchlist days saved before the change keep the old limit unless `watchlist-backfill` is run.)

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

## Owner's Colab backtest (Dec 2026): robust, but about level with SPY

> **Numbers in this section are out of date.** They were run before the 24 Dec earnings-date fix and with
> two companies stored twice. The clean LP base is 10.5% a year, max drawdown −31.7% (next section).

The owner's own Colab backtest (not in this repo) uses the **same LP conditions and settings** as the live
watchlist, plus their own filters and exits. (Corrected 26 Dec: the signal days are not the same, and it had
no ATR% minimum; see the last section.) It was reviewed, corrected and stress-tested here.

**Scripts:**
- **Script 1:** builds `market_data_full_2015_2026.csv` and earnings data from BigQuery.
- **Script 2B v2.6.0:** writes one trade log of signals. Entry at the next open.
- **Script 3:** a $100k, 10-position, cash-limited account over that trade log, equal weight on current
  equity, 0.05% per side.

**Rules in the trade log (2B):**
- Signals: RS ≥ 92; close > EMA50/EMA200 and SMA50 > SMA200; one day's dollar volume ≥ $6M;
  ATR% ≤ 6.5; −5 to +5 ATR from SMA50; no Biotechnology.
- Market: **breadth ≥ 55%** of stocks above their SMA50 on the signal day.
- Entries: at most 5 new entries a day and 3 per sector.
- Exit: **2 closes below (highest EMA10 since entry − 5%)**, sold at that close. On days the close is
  ≥ +20%, the stop is 3% below. An emergency exit applies once a trade has been +20%.
- Earnings: no entry within 2 days of a report. Two days before a report: sell half if ≥ +8%,
  otherwise sell all.

**Account rules (Script 3):** new trades only if SPY > SMA200 or VIX ≤ 22.

**Quirks in the exit (left as they are; the owner may revisit):**
- The "+3% lock" never applies, because Tier 1 is set to 999%.
- The 3% stop applies only on days the close is still ≥ +20%.
- The half kept through earnings is held through later reports too.

**Simulation shortcuts found in Script 3, and their cost (base settings):**
1. **Same-day cash:** a position sold at the close freed its cash and slot for buys at that same
   morning's open. This was the biggest shortcut.
2. **The earnings half:** the half sold before earnings was ignored, and the whole position was sold
   at the final exit price.

Fixing both lowered the base result from **17.8% to 12.2% a year**. The owner now has a Script 3 with
`REALISTIC_FILLS = True`, which fixes both. It also adds a return-by-year table and one line per run
in `/content/sensitivity_results.csv`.

**Not yet corrected:** exits at the triggering close instead of the next open. That would lower the
result a little more.

**Results, realistic fills, Mar 2015 – Dec 2026.** Sensitivity check: one setting changed at a time.
SPY over the same period: **13.1% a year on price** (about 14.5–15% with dividends), max drawdown −33.7%.

| Run | CAGR | Max DD | Win rate | Avg positions | Positive years |
|---|---|---|---|---|---|
| **Base** (RS 92, stop 5%, breadth 55%) | **12.2%** | −31.6% | 43.9% | 6.95 | 10/12 |
| RS 90 | 10.5% | −29.5% | 43.1% | 7.11 | 10/12 |
| RS 94 | 12.9% | −28.6% | 44.1% | 6.63 | 10/12 |
| Stop 4% | 11.0% | −28.7% | 41.4% | 6.79 | 10/12 |
| Stop 6% | 12.3% | −32.0% | 45.4% | 7.14 | 10/12 |
| **Breadth off** | **6.6%** | −38.1% | 40.6% | 8.79 | 7/12 |

Base by year: 2015 5.4, 2016 13.5, 2017 23.5, 2018 9.6, 2019 20.1, 2020 39.4, 2021 −3.0, 2022 −17.7,
2023 23.0, 2024 0.7, 2025 27.2, 2026 13.3 (%). The worst drawdown ran Feb 2021 – Jan 2023.

**Regime filter test (failed):** read-only mode `regime-history` (run 51295781719) gave the pipeline's
breadth regime for every day from 2015. On the post-filter trade log, two rules were tested against a
bar set beforehand: beat "no rule" in both 2015–2020 and 2021–2026. Both failed. They cut the 2021–22
loss, but lowered CAGR in both periods.
- No new trades in BEAR.
- New trades only in BULLISH.

Trades signalled in a BEAR regime averaged +2.25%, the best of the three regimes: the regime lags, and
it removes good early entries.

**Breakout test (BO, failed):** the owner's Script 2D is 2B with the LP signal replaced by a plain
breakout: close above the highest high of the previous 5 days, buy at the next open, at most one signal per
stock every 10 bars. Everything else is unchanged. Pass bar, set beforehand: ≥ 2 points a year above the LP
base, a drawdown no deeper, and better in both halves.

| | LP base | BO |
|---|---|---|
| CAGR | 12.2% | 12.0% |
| Max drawdown | −31.6% (Feb 2021 – Jan 2023) | −29.6% (Jan – Dec 2026) |
| 2015–2020 / 2021–2026, a year | 18.1% / 6.1% | 19.1% / 5.0% |
| Win rate / payoff | 43.9% / 1.75× | 43.9% / 1.65× |

BO by year: 2015 0.7, 2016 20.6, 2017 22.5, 2018 17.4, 2019 12.6, 2020 45.3, 2021 15.5, 2022 −13.1,
2023 6.4, 2024 9.2, 2025 21.1, 2026 −4.9 (%).

BO fails the bar: it is about equal to LP. So the LP setup is neither the edge nor a drag; the result comes
from the filters (RS, breadth) and the exit. BO is not added to the watchlist. LP and BO do well in different
years; running both together was not tested, and would need its own pass bar first.

**Conclusions and decisions:**
- **Not curve-fitted.** Every neighbouring setting stays within about 1.7 points of the base.
- **The breadth filter is the main edge.** Without it, returns roughly halve.
- **No version beats SPY.** The best is RS 94 at 12.9%, against SPY's 13.1% on price. Drawdowns are
  similar or slightly milder.
- **The live LP stays unchanged** (owner's decision). No further entry tweaks: the same 11 years have
  been used many times.
- **Holding SPY with the idle cash** was proposed: about 30% of the account is uninvested on average.
  The owner declined it for now.
- **If work resumes,** the only untested ideas left are exit-side:
  - the +3% lock as intended;
  - exits at the next open.

  Set the pass bar first, and compare against SPY including dividends.

**Tools added for this work (read-only modes on the Actions page):**
- `regime-history`: daily breadth regime from a start date. The full list is in the log.
- `yahoo-probe`: the raw Yahoo bars for given tickers.

## 25 Dec 2026: clean LP base, EPR and market filters

All runs are the owner's Colab scripts, Mar 2015 – Dec 2026, `REALISTIC_FILLS = True`, breadth ≥ 55% on,
regime filter "SPY > SMA200 or VIX ≤ 22" on, unless stated. SPY: 13.1% a year on price, max drawdown −33.7%.

### Why the LP base moved from 12.2% to 10.5%

| LP run | CAGR | Max DD | 2015–2020 / 2021–2026, a year |
|---|---|---|---|
| Old earnings dates (23 Dec) | 12.2% | −31.6% | 18.1% / 6.1% |
| New earnings dates | 11.0% | −33.1% | 15.3% / 6.4% |
| **New dates, no duplicate tickers = clean base** | **10.5%** | **−31.7%** | **14.8% / 5.9%** |

- **Earnings dates (proven).** On 24 Dec, 3,131 missing report dates were added to `historical_earnings`
  (1,549 from 2015 on, 94 stocks). Taking them out again gave 12.17%, with every year 2015–2025 equal to the
  old table. The old result sometimes held stocks through reports it did not know about.
- **Duplicate tickers.** IAC = PPLI and GLPG = LKFT have the same price history. The old names (IAC, GLPG)
  are already `delisted` in `company_profile`; in the scripts use
  `EXCLUDE_LIST = ["SPY", "QQQ", "VIX", "IAC", "GLPG"]`. Check for new pairs each time the CSV is rebuilt.
- PPLI has only 25 earnings dates (probably none before mid-2020). Left as is.
- Clean base by year: 2015 4.3, 2016 8.4, 2017 22.9, 2018 10.8, 2019 12.3, 2020 32.3, 2021 −2.6,
  2022 −17.7, 2023 18.8, 2024 3.9, 2025 29.2, 2026 10.3 (%). Win rate 43.4%, payoff 1.72×.

**These results are fragile.** Five fewer trades in the log moved the CAGR by 0.5 points; one changed trade
shifts which stocks fill the 10 slots afterwards. Differences of 1–2 points between versions are not evidence.
The older LP sensitivity runs (RS, stop, breadth off, breakout) used the old dates and were not repeated.

### EPR as a strategy: failed, closed

Signal quality, 24 months to 24 Dec 2026 (2,016 signals): 20-day average 3.76% against 3.69% for any watchlist
day. Against other watchlist stocks on the same dates: −0.25 points (95% range −1.4 to +0.8). The December
`lp-study` runs show the same for 2016–2026. No edge from the signal itself.

Portfolio runs. Pass bar, set beforehand: CAGR above SPY, drawdown no deeper than SPY's, better than LP in
both halves. All failed.

| EPR version | CAGR | Max DD | 2015–2020 / 2021–2026, a year |
|---|---|---|---|
| Own exit (−15% stop, 30 bars), chandelier on | 8.4% | −34.7% | 11.5% / 5.3% |
| Own exit, chandelier off | 6.8% | −36.1% | 8.2% / 5.3% |
| LP filters and LP exit | 10.4% | −30.2% | 13.1% / 7.6% |
| LP filters and LP exit, regime filter off | 10.7% | −32.6% | 15.3% / 6.2% |

- These used the new earnings dates but still had the duplicate tickers (3 extra trades per log).
- With LP's filters and exit, EPR is level with the clean LP base. As with the breakout test, the entry signal
  makes almost no difference.
- EPR stays on the watchlist as a marker only.

### Market filters on LP

New earnings dates, duplicates still in, so compare with 11.0% / −33.1%:

| Change | CAGR | Max DD | 2022 |
|---|---|---|---|
| None (SPY regime filter) | 11.0% | −33.1% | −18.5% |
| Regime filter off | 10.7% | −34.1% | −18.0% |
| QQQ instead of SPY | 9.9% | −35.3% | −15.3% |
| Half-size positions when SPY < SMA200 | 9.1% | −33.9% | −14.2% |

- QQQ and half size failed the bars set beforehand. Both are off; the SPY filter stays on.
- **2022:** breadth was ≥ 55% on 74 of 251 days, 51 of them in Aug, Nov and Dec, mostly in rallies that failed.
  Pausing after failed setups would have hurt (LP did better after weak spells in both `lp-study` periods), and
  a shrinking watchlist was not a consistent warning.
- Script 3's "FILTER FAILURES DURING DRAWDOWN" count is wrong (rows are renumbered first). Ignore it.

### Decisions

- (Replaced on 26 Dec: the base is now 10.0%.) Use 10.5% as the LP base. LP trails SPY by about 2.6 points a year, before SPY's dividends.
- No more filter or entry-signal tests on these years.
- Only suggested next test, not built: run LP about 200 times, each skipping a random 5% of trades, to see the
  realistic range of results.

## 25 Dec 2026: monthly RS rotation (top 30), failed its pass bar

Read-only mode `rotation-test` (`pipeline/rotation_test.py`), run 51806157672, Jan 2015 – 24 Dec 2026, 0.2% per
side. Rules and pass bar were committed before the run: ≥ 3 points a year above an equal-weight portfolio of all
liquid stocks (same days and costs), overall and in both halves, and a daily max drawdown no worse than −35%.

| Portfolio | CAGR | 2015–2020 / 2021–2026 | Max DD | Best 10 months at 0% |
|---|---|---|---|---|
| SPY (price only) | 13.0% | 12.7% / 13.4% | −33.7% | |
| Equal-weight, all liquid stocks | 7.2% | 7.3% / 7.1% | −42.2% | |
| Original: top 30 by RS | 21.4% | 17.7% / 25.3% | −47.3% | 3.4% |
| Smooth: max 6 per sector, inverse-volatility weights | 23.1% | 20.0% / 26.2% | −46.6% | 5.2% |

- Both pass the return part and fail the drawdown part. At 0.5% per side: 12.9% and 14.6%.
- **Survivorship is confirmed:** no ticker in `stock_daily_metrics` stops trading before 2026 (57 do in 2026), and
  TWTR, ATVI, SIVB, FRC, SGEN, SPLK, ZEN and HZNP are all missing. Every backtest on this table is flattered.
- The old script's buy-day volume added only about 1 point a year; its low cost (0.05%) added about 4.5.
- Do not tune filters or stops on these years. Reopen only with data that includes delisted stocks.

## 26 Dec 2026: ATR% fix, exit tests and pausing

Same setup as the 25 Dec runs: owner's Colab scripts, Mar 2015 – Dec 2026, `REALISTIC_FILLS = True`, breadth
≥ 55%, SPY/VIX regime filter on, duplicate tickers excluded. Script 2B is now v2.8.1 (owner's copy, not in
this repo).

### ATR% minimum: the new base is 10.0%

Script 2B only had the ATR% ≤ 6.5 cap. The live watchlist also needs ATR% ≥ 3.5, so the backtest was buying
stocks the watchlist never shows. v2.6.1 adds the minimum on the signal day, and blocks rows with no ATR%.

| LP base | CAGR | Max DD | 2015–2020 / 2021–2026, a year | Win rate / payoff |
|---|---|---|---|---|
| Old (no minimum) | 10.5% | −31.7% | 14.8% / 5.9% | 43.4% / 1.72× |
| **New (3.5–6.5)** | **10.0%** | **−30.2%** | **11.9% / 7.6%** | **42.6% / 1.75×** |

- New base by year: 2015 10.5, 2016 5.7, 2017 21.5, 2018 −1.7, 2019 9.1, 2020 29.3, 2021 1.3, 2022 −16.0,
  2023 36.2, 2024 −5.1, 2025 14.6, 2026 23.1 (%). Average positions 6.15.
- The change is within the noise. It is kept because it matches the watchlist, not for its return.
- All earlier Colab runs (sensitivity, breakout, EPR with LP filters, market filters) had no minimum and were
  not repeated.

### Exit tests: all failed, the original exit stays

Pass bar, set beforehand: CAGR ≥ 12.0%, drawdown no deeper than −30.2%, better than the new base in both halves.

| `EXIT_MODE` | CAGR | Max DD | 2015–2020 / 2021–2026, a year | Win rate / payoff |
|---|---|---|---|---|
| `EMA_PCT`: original, 2 closes below highest EMA10 − 5% | 10.0% | −30.2% | 11.9% / 7.6% | 42.6% / 1.75× |
| `STOP_EMA_2_STAGES`: 5-day-low stop, then close < EMA20 after +1R | 10.0% | −31.8% | 7.7% / 11.9% | 40.2% / 1.98× |
| `EMA_ONLY`: close < EMA20 from entry | 6.6% | −33.5% | 6.3% / 6.6% | 35.0% / 2.25× |

- The two EMA modes sell at the next open; the original still sells at the triggering close, which flatters it a
  little.
- Not run: `STOP_EMA_PCT` and the EMA10 versions. The trade logs already showed that the stop hurts, and EMA10
  is tighter still.
- **The 5-day-low stop hurt.** On 1,817 trades taken by both exits, it sold 894. Those lost 6.9% on average,
  against 5.1% with the original exit, and 35 of them made 20% or more with the original exit.
- The stop can also be very wide after a gap up: over 12% below entry on 301 of 2,093 trades.
- With `STOP_EMA_2_STAGES` the account was lower at the end of 2022 than at the end of 2017, and about 62% of its
  profit came in 2025–26.

### Pausing after losses: failed

Trades signalled when at least 4 of the last 5 closed trades had lost, against all others. These are averages per
trade over every trade that passed the filters, not account returns.

| Exit | 2015–2020 | 2021–2026 | Signals inside the Feb 2021 – Dec 2022 drawdown |
|---|---|---|---|
| Original | +4.1% vs +2.8% | +3.6% vs +0.6% | +2.0% vs −2.3% |
| 5-day-low stop + EMA20 | +2.9% vs +1.3% | +1.7% vs +1.1% | +0.1% vs −1.4% |

Pausing would have skipped the better trades. Don't turn this round into "buy more after losses": the trades come
in clusters, and resampling by month gives a range that includes no difference.

### Other findings from the trade logs

- With the original exit, the best 72 of 2,017 trades equal the whole net return. The median trade loses 2.4%.
- RS, RS change, ATR%, RSI, distance from SMA50 and from the 52-week high at the signal had almost no link to the
  result (rank correlations within ±0.13 in both halves).

### Known mismatch, not fixed: signal days

The live watchlist signals only on the first day LP turns True. Script 2B uses a 5-bar cool-down instead: it
signals again every 5 bars while LP stays True, and skips a new setup that starts within 5 bars of the last signal.
Its trend check also differs: close > EMA50 and EMA200 with SMA50 > SMA200, where the watchlist needs close above
SMA50 and SMA200.

### Decisions

- Use 10.0% as the LP base. LP trails SPY (13.1% on price) by about 3 points a year, before SPY's dividends.
- The exit question is closed: keep the original exit. No pausing rule.
- Still open, in this order: match the signal days to the watchlist (a correction, so keep the result either way),
  then the random-skip test.

## 26 Dec 2026: RS rotation, top 50 against top 30, failed its rule

Mode `rotation-test` with the ticker field set to `top50`, run 51897209680, Jan 2015 – 24 Dec 2026. The rule was
committed before the run: 50 replaces 30 only if its daily max drawdown is at least 5 points smaller and its CAGR
no more than 2 points lower. **The drawdown was only 3.0 points smaller, so it failed**; the CAGR was 3.5 points higher.

| Portfolio (0.2% per side) | CAGR | 2015–2020 / 2021–2026 | Max DD (daily) | CAGR at 0.5% per side |
|---|---|---|---|---|
| SPY (price only) | 13.0% | 12.7% / 13.4% | −33.7% | |
| QQQ (price only; stand-in for NDQ on the ASX) | 17.9% | 21.4% / 14.4% | −35.1% | |
| Equal-weight, all liquid stocks | 7.2% | 7.3% / 7.1% | −42.2% | |
| Top 30, sell everything monthly | 21.4% | 17.7% / 25.3% | −47.3% | 12.9% |
| Top 50, sell everything monthly | 24.9% | 21.0% / 29.0% | −44.2% | 16.2% |
| Top 30 KEEP | 29.0% | 25.7% / 32.4% | −43.0% | 25.1% |
| Top 50 KEEP | 32.3% | 29.0% / 35.6% | −43.4% | 28.6% |

- KEEP (information only, no pass bar): hold the stocks that stay on the list, sell those that drop off, buy the new
  ones and resize all to equal weight, at the month's first open. About 18 of 50 names change each month.
- Never resizing was worse in a replay of the owner's Colab trade log at 0.2% per side: 30.8% a year against 32.9%,
  month-end drawdown −39.4% against −32.1%.
- The owner's Colab Script 5 showed 30.7% and −28.9% for top 50. It checks drawdown at month-ends only, charges
  0.05% per side and still uses buy-day volume, so don't compare it with the table above.
- Delisted stocks are missing, which flatters the rotation but not QQQ. If that is worth 1% a month (an assumption,
  not a measurement), top 50 KEEP falls to about 17%, level with QQQ. Australian tax would also hit the rotation
  harder: in the trade log only 2.5% of holdings lasted 12 months.

Suggested to the owner, not yet decided: paper trade the top 50 KEEP version and track the top 30 alongside it (the
first 30 names of the same list). The owner said on 26 Dec that most of the money stays in NDQ. No more tests of
portfolio size on these years.

## 27 Dec 2026: new LP rule and Colab breakout tests, all failed

### New LP rule (mode `lp-new`): failed

The owner's redefined Launch Pad (rules in the docstring of `pipeline/lp_new.py`) against the live LP and a plain
breakout (BO: buy-stop at the 5-day high), same stops and exits for all three. Pass bar, fixed before the runs:
higher average R than both in at least 7 of the 11 years 2016–2026. **It beat both in 5 (2016–2019 and 2022).**
It gave about 12 trades a month.

| Average R | NEW | LP | BO |
|---|---|---|---|
| 2016–2020 (run 52104072858) | 0.35 | 0.31 | 0.30 |
| 2021–2026 (run 52104124358) | 0.01 | 0.03 | 0.09 |

Look-back 10 or 20 days and a looser EMA20 limit (1.5) didn't rescue it. A big red candle before the signal showed
no steady pattern. Don't tune it and retest on the same years. The live LP rule stays.

### Breakout in Colab (Script 2D): failed

Same filters as the 9.98% LP base (ATR% 3.5–6.5, realistic fills, fixed earnings dates), 10 positions, Jan 2015 –
Dec 2026. 2D v1.1.0 has the original exit (EMA10 − 5%). v1.2.0 adds the `EXIT_MODE` choices of 2B v2.8.1.

| | CAGR | 2015–2020 / 2021–2026 | Max DD | 2026 |
|---|---|---|---|---|
| LP, original exit | 9.98% | 11.9% / 7.6% | −30.2% | +23.1% |
| BO, original exit | 11.80% | 14.9% / 8.6% | −29.0% | −7.3% |
| BO, original exit, 11 positions (information only) | 11.66% | 13.9% / 9.3% | −25.7% | −3.8% |
| LP, `STOP_EMA_2_STAGES` | 9.99% | 7.7% / 11.9% | −31.8% | – |
| BO, `STOP_EMA_2_STAGES` | 8.64% | 9.3% / 7.9% | −37.6% | −20.4% |

- **BO, original exit.** Bar: CAGR at least 12.0%, drawdown no deeper than −30.2%, both halves better than LP. It met
  all but the CAGR, so it narrowly failed. The lead over LP comes from 2020 (+61% against +29%); without 2020 they
  finish level. Going from 11 positions to 10 moved single years by up to 10 points, so a gap of 1–2 points a year
  is not evidence.
- **BO, 5-day-low stop then EMA20.** Bar: CAGR at least 10.3%, drawdown no deeper than −32%. It failed both.
- These replace the older 12.0% BO result above, which had no ATR% minimum and the old earnings dates.

### Decisions

- Keep the live LP. Don't replace it with the new rule or the breakout.
- No more entry or exit tests on these years.
- Suggested to the owner for real LP trades, not yet confirmed: `STOP_EMA_2_STAGES`, because its stop can sit with
  the broker overnight and LP's CAGR was the same. Its path was worse, though: see "Exit tests" above (the stop
  hurt trade by trade, no gain from 2017 to 2022, about 62% of the profit in 2025–26).

## 27 Dec 2026 (later): next-open sales are the new base; BO near EMA20 failed

### `EMA_PCT` now sells at the next open

Scripts 2B v2.9.0 and 2D v1.4.0 (`SELL_NEXT_OPEN = True`). The signal is unchanged: 2 closes in a row below the
highest EMA10 − 5%, or the one-close crash exit after +20%. Before, the sale was at the triggering close, which
can't be known in time. This is a correction, so it has no pass bar and the new numbers replace the old ones. Same
filters and market data as the runs above, 10 positions, realistic fills.

| | CAGR | 2015–2020 / 2021–2026 | Max DD | Win rate / payoff |
|---|---|---|---|---|
| LP, sold at the close (old) | 9.98% | 11.9% / 7.6% | −30.2% | 42.6% / 1.75× |
| **LP, sold at the next open** | **9.67%** | 12.3% / 6.6% | −30.4% | 43.0% / 1.71× |
| BO, sold at the close (old) | 11.80% | 14.9% / 8.6% | −29.0% | 42.4% / 1.77× |
| **BO, sold at the next open** | **10.86%** | 11.6% / 10.0% | −27.0% | 42.7% / 1.77× |

By year, next open (%):

| | 2015 | 2016 | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| LP | 12.0 | 14.1 | 7.7 | 2.7 | 9.2 | 30.2 | −2.6 | −13.8 | 30.9 | −7.5 | 13.9 | 26.7 |
| BO | 7.0 | 22.8 | −1.2 | 5.9 | 13.9 | 23.3 | 10.5 | −15.8 | 34.5 | 11.9 | 22.8 | 2.9 |

- BO is still under its 12.0% bar and now trails LP in the first half. The two count as a tie.
- Selling one night later moved BO's 2020 from +61.4% to +23.3% and its 2019 from −0.8% to +13.9%, most likely
  because different trades fit in the 10 slots. Single years, and gaps of 1–2 points a year, are mostly noise.
- This replaces the remark above that BO's lead comes from 2020: in this run BO trails LP in 2020.
- `STOP_EMA_2_STAGES` already sold at the next open when its EMA20 trail triggered, so its numbers stand
  (LP 9.99%, BO 8.64%).

### BO only near EMA20: failed

Script 2D v1.3.0: a breakout counts only if its close is within a set number of ATRs of EMA20. Sold at the close
(old way). Bar: CAGR at least 12.0%, drawdown no deeper than −30.2%, both halves better than LP's 11.9% / 7.6%.
The bar was agreed for a limit of 1.0×; **the owner's run used 1.3×.** The 1.0× version was not run.

| | CAGR | 2015–2020 / 2021–2026 | Max DD | Trades | Fully invested days |
|---|---|---|---|---|---|
| BO, no limit | 11.80% | 14.9% / 8.6% | −29.0% | 2,409 | 40.1% |
| BO, within 1.3× ATR of EMA20 | 5.89% | 3.0% / 8.7% | −34.5% | 1,142 | 20.3% |

The limit left fewer and weaker trades (win rate 38.1%) and more cash. The drawdown ran from September 2016 to
June 2020.

### Decisions

- LP base: 9.67% with `EMA_PCT`, 9.99% with `STOP_EMA_2_STAGES`. SPY made about 13.1% on price.
- Keep LP; BO is not added to the live page. Recommended to the owner: no more entry or exit tests on these years.

## 31 Dec 2026: Reload (RLD, called HILL in the scripts), a paper-trading candidate with `EMA_PCT`

The owner's own idea, first drawn in Pine, then tested in Colab with Script 2B v2.11.0 (`SIGNAL_MODE = "HILL"`,
owner's copy, not in this repo). The owner named it **Reload (RLD)**. The scripts and saved logs still say HILL, and
so do the tables below.

On the watchlist it is `_reload` in `pipeline/watchlist.py` (settings `RLD_*` in `config.py`): an RLD mark on the
chart, a tag in the list and a tile. The chart data key is `reload`, because `rld` was already the "RS line leads
price" dot. The mark does not check breadth or the 5% gap. Stored past days before the first run with it have no
RLD tags in their list, but the charts show the marks. The signal legend on the chart can be clicked to hide or
show each signal; this affects the chart only.

### The rule

"×ATR from EMA20" is (close − EMA20) ÷ ATR14; the same for SMA50. ATR14 is the simple 14-day average. The two
"5-day lines" are the 5-day averages of those multiples.

- The EMA20 5-day line made a top in the last 20 days, then dipped at least 0.5 below it.
- Both 5-day lines have risen 2 days in a row, and both multiples are at or above their own 5-day line.
- ×ATR from EMA20 is above 0 and at most 1.9. ×ATR from SMA50 is at least 0.1.
- First day of a run only. RS ≥ 92, close > SMA50 and ≥ SMA200, ATR% 3–6.5 (4–6.5 since the test below), breadth ≥ 55%.
- Skip if the next open is more than 5% below the signal day's open.
- Earnings rule and the per-day and per-sector entry limits are the same as LP.

### Full account, 2015–2026 (Script 3, realistic fills, 10 positions)

| | CAGR | 2015–2020 / 2021–2026 | Max DD | Win rate / payoff |
|---|---|---|---|---|
| **Hill, `EMA_PCT` next open** | **14.81%** | 16.0% / 13.3% | −28.6% | 43.9% / 1.87× |
| Hill, `STOP_EMA_2_STAGES` | 10.71% | 6.4% / 14.8% | −31.8% | 44.9% / – |
| Hill, `ATR_TRAIL` (22 days, 3×ATR) | 9.21% | 9.9% / 8.5% | −30.5% | 38.8% / 2.00× |
| LP, `EMA_PCT` next open | 9.67% | 12.3% / 6.6% | −30.4% | 43.0% / 1.71× |
| LP, `STOP_EMA_2_STAGES` | 9.99% | 7.7% / 11.9% | −31.8% | 40.2% / 1.98× |
| LP, `ATR_TRAIL` (22 days, 3×ATR) | 3.0% | – | – | – |

- `STOP_EMA_2_STAGES` was run first and called a tie with LP, so `EMA_PCT` was a second try and `ATR_TRAIL` a third.
- `ATR_TRAIL` needed CAGR above 14.8% and a drawdown smaller than 28.6%. It missed both.
- All three hill drawdowns start on 30 June 2026. Similar stocks fell together, and the exit hardly mattered.

### Luck checks on the trade logs (own simulation, within about 1.2 points of Script 3)

The first two pass marks were set before the logs were seen: beat LP in at least 80% of runs, and still beat LP
without the best trades. The shuffle was added afterwards. The LP `EMA_PCT` log here is the older one, sold at the
close.

| CAGR | Hill `EMA_PCT` | LP `EMA_PCT` | Hill 2-stage | LP 2-stage |
|---|---|---|---|---|
| Random 10% of trades left out (median of 600) | 13.2% | 9.9% | 9.5% | 10.1% |
| Without its 10 best trades | 7.5% | 2.5% | 3.1% | 4.5% |
| Same-day order shuffled (median of 600) | **11.7%** | 10.7% | 6.5% | **11.8%** |

- Hill with `EMA_PCT` passed both marks: it beat LP in 92% of the left-out runs and stayed ahead without its best trades.
- The shuffle says **about 12% a year is the realistic figure, not 14.8%.** That is level with LP and the 2-stage stop.
- Per trade, hill is no better than LP (+2.0% against +2.3%, `EMA_PCT`).
- Without 2020 and 2021 the hill account made 6.8% a year against LP's 8.8%.
- Its worst 25 trades of the 2026 drawdown looked the same on the signal day as its big winners, so there is no
  filter to add. Position size is the lever.

### Tighter limit on ×ATR from EMA20: worse, 1.9 stays

Estimate from the hill `EMA_PCT` trade log in the same simulation, not a new Colab run. Its yearly return is close to
Script 3, but its drawdowns are smaller (−18% against Script 3's −28.6% for 1.9), so compare the rows only with each
other.

| Limit | CAGR | Same-day order shuffled (median of 400) | Max DD | Per trade | Trades in log |
|---|---|---|---|---|---|
| **1.9 (kept)** | **14.7%** | **11.7%** | −18% | +2.0% | 2,240 |
| 1.7 | 12.2% | 9.8% | −23% | +1.8% | 1,933 |
| 1.5 | 12.5% | 9.5% | −25% | +1.4% | 1,603 |
| 1.3 | 9.2% | 7.9% | −26% | +1.4% | 1,284 |

- The 637 trades between 1.5 and 1.9 averaged +3.4%, better than the ones a 1.5 limit keeps.
- Trades were only removed from the log. With the real 1.5 rule some stocks would signal a few days later; those
  trades are missing. A replay of about 2½ years with the exact rule was also lower: +3.3% a trade against +4.0%.
- Part of the gap may be luck: removing the same number of trades at random gave 7% to 15% a year (5–95% range).
- No Colab run needed.

### ATR% minimum of 4.0, for both signals (31 Dec 2026)

Colab, maximum 6.5 throughout, `EMA_PCT` next open. "Typical" is the median after shuffling the same-day order in our own
simulation, and is worth more than the single run. For LP 3.5 it uses the older log, sold at the close.

| | Gap skip | CAGR | Max DD | 2015–2020 / 2021–2026 | 2022–2026 | Typical |
|---|---|---|---|---|---|---|
| Hill 3.0 | on | 14.81% | −28.6% | 16.0% / 13.3% | 8.4% | 11.8% |
| **Hill 4.0** | on | 16.35% | −25.9% | 21.5% / 11.5% | 4.2% | **16.8%** |
| Hill 4.0 | off | 19.38% | −27.4% | 23.5% / 15.5% | 7.7% | 16.5% |
| LP 3.5 | off | 9.67% | −30.4% | 12.3% / 6.6% | 8.6% | 10.8% |
| LP 4.0 | on | 12.43% | −35.8% | 14.7% / 10.0% | 7.8% | 12.0% |
| **LP 4.0** | off | 12.64% | −30.9% | 15.4% / 9.8% | 9.0% | 11.8% |

- LP's bar was CAGR at least 12% and a drawdown no deeper than −30.4%, gap skip off. It missed the drawdown by half a point.
- The gain is about +4.7 points for Hill and only +1 for LP. The rest of LP's jump was the order of trades.
- **4.0 was chosen after seeing the data.** It is the peak of eight cut-offs (Hill, typical: 3.0 11.8%, 3.25 9.6%,
  3.5 10.4%, 3.75 12.7%, 4.0 16.5%, 4.25 15.4%, 4.5 12.5%, 5.0 11.6%). Expect about 12–15% from Hill, not 16–19%.
- Without its 10 best trades: Hill 4.0 10.9%, LP 4.0 7.6%.
- The 5% gap skip makes no difference to the return (typical results within 0.3 points). It stays on: the skipped
  trades had a median loss of about 4%, and the 19.38% was a lucky order.
- LP by ATR% in the 2½-year replay, `EMA_PCT` / 2-stage, a trade: 3.5–4.0 +5.8% / +2.9%, 4.0–6.5 +5.4% / +2.9%, 6.5–8.0
  +3.7% / +3.3%, above 8.0 about +0.6% / +1.3%. So the maximum matters more than the minimum for LP.
- **Looser maximum ATR% for RLD: tested, no gain, stays at 6.5** (asked after OKTA, 17 Dec 2026, was blocked at 8.15%).
  Colab, minimum 4.0, gap skip off, as max: CAGR / max DD / 2015–2020 / 2021–2026 / 2022–2026. 6.5: 19.38% / −27.4% /
  23.5% / 15.5% / 7.7%. 8.5: 18.59% / −28.49% / 19.1% / 17.5% / 11.1%. 9.5: 17.73% / −27.59% / 18.3% / 16.6% / 8.0%.
  The bar for 8.5, set before the run, was better than 6.5 on both CAGR and drawdown. The three are close enough to be
  luck, and the two new logs were not shuffled. In the 3-year replay the gain sat in one band (7.5–8.5, +7.9% a trade,
  154 trades) with weak bands either side, and losses over 10% rose with ATR% (25% of trades at 4.0–6.5, 46% at 8.5–10).
- Not run: LP 4.0 with `STOP_EMA_2_STAGES`, the owner's real exit. Bar: CAGR at least 12%, drawdown no deeper than −31.8%.

**Live page since 31 Dec 2026: LP and RLD marks need ATR% 4.0–6.5 on the signal day** (`LP_ATR_PCT_*`, `RLD_ATR_PCT_*`).
The watchlist itself still starts at 3.0, and EPR, BF and PP have no range. Lists stored for earlier days keep their
old tags. An LP run that starts outside the range gets no mark later.

### The stop line on the chart is now `EMA_PCT` (31 Dec 2026)

The 3×ATR line was the worst exit in the tests, so the watchlist chart shows `EMA_PCT` instead, as "EMA10 stop"
(`ema10_stop` in `pipeline/watchlist.py`, settings `STOP_*`). It follows LP and RLD marks on days with RS ≥ 92 and a
close above SMA50 and SMA200, bought at the next open, one trade at a time. It leaves out breadth and earnings. Sell days
matched 496 of 500 trades in the owner's logs; the other 4 had sold half before earnings.

The page's line never moves down, at the owner's request. In Script 2B it drops when the gain slips back under 20% (3% gap
back to 5%). On about 2½ years of signals at ATR% 4.0–6.5 the two are level, never-down against 2B, a trade: LP +3.6%
against +3.7%, RLD +2.1% both; 165 of 2,352 sells changed. The 11-year Colab results use the 2B version.

**It is not the owner's real LP exit**, which stays `STOP_EMA_2_STAGES`. LP at ATR% 4.0–6.5, same-day order shuffled:

| LP exit | Typical CAGR | 2015–2020 / 2021–2026 | 2022–2026 | Trades losing over 10% |
|---|---|---|---|---|
| `EMA_PCT` | 11.8% | 14.2% / 9.6% | 7.8% | 18% |
| `STOP_EMA_2_STAGES` (from the 3.5 log) | 11.9% | 9.0% / 14.6% | 17.2% | 12% |

A tie on return. The 2-stage stop has a real order at the broker. Hill at 4.0: 16.8% with `EMA_PCT`, 11.9% with 2-stage.

The chart also draws a **dotted guide line** (`guide_stop`): the same rule after any other mark (EPR, BF, PP, or an LP
outside the rules), only while no LP or RLD line is running. Both lines show from the signal day itself, at 5% below that day's EMA10. **It is a guide, not a tested exit.** Clicking EMA10, EMA20,
SMA50, SMA200 or EMA10 stop above the chart hides that line; the choice is kept in the browser.

Same day, page layout: the number boxes are gone (the numbers are in the chart's own lines), the signal tiles are one row
of buttons, signal names on the chart move up instead of overlapping, and each pane folds by its
title (RSI, SMA50/200 distance and RS rating start folded). Choices are kept in the browser.

### Also looked at: RS line cross

RS line crossing its 21-day EMA near EMA20: a replay of about 2½ years gave +4.7% a trade with `EMA_PCT`, the same
with or without the cross, and below LP's +5.4%. No Colab run; closed.

### Decisions

- Real money stays on LP with `STOP_EMA_2_STAGES`.
- The hill rule with `EMA_PCT` and ATR% 4.0–6.5 is now fixed and goes on paper only. Compare after 30 closed trades of each.
- No more exit tests and no changes to the hill settings. The one exception is `STOP_EMA_PCT` (`EMA_PCT` plus the
  5-day-low stop), to be run once only if the owner wants to trade hill with real money. Bar: CAGR at least 12%,
  drawdown no deeper than −28.6%.
- The RLD mark is there to make paper tracking easier. It is not a reason to trade it with real money.

## 1 Jan 2027: Momentum 50 page (live record of the RS rotation)

`pipeline/momentum.py`, page `docs/momentum.html`, table `momentum_picks`. Not traded: the owner wants to follow it before
deciding, and would then probably buy only the top 30. The backtest failed its drawdown bar and is flattered by missing
delisted stocks (sections of 25 and 26 Dec 2026), so this record is the fair test. Judge it after at least a year.

- Same ranking and same arithmetic as the KEEP rows of `rotation_test.py` (`keep_equity` is shared). The first 30 of the
  list are followed as well.
- The nightly run saves a new list on the last trading day of a month, before the next open. `site-only` does too. The
  table is written only when that day's partition is empty, so a saved list never changes. Don't edit or delete one. The one
  exception is `momentum-repick`, which refuses once the list's first open has passed.
- Stocks that hardly move are left out (median of the last 10 daily moves under 0.25%): they are mostly takeovers such as
  BRZE and LIND. Rule, bar and results: STUCK in `rotation_test.py`, mode `rotation-test` with the ticker field `stuck`.
- The first list is picked on 31 Dec 2026 (`M50_FIRST_PICK_DAY`). If it is saved after 4 Jan 2027's prices are loaded,
  the page says it was saved late; it is still picked only from 31 Dec data.
- A problem here never stops the nightly run: the page then says the list is not available.
- `momentum-trial` shows the list and results without saving anything. Tests: `tests/test_momentum.py`.
- About 37 of the 50 are normally on the watchlist too; the other 13 fail other watchlist rules.
- Every stock on the newest list opens its chart, from the Momentum 50 page and from Sectors & Groups. If it is not on today's watchlist, the Watchlist page adds it as one extra row on top with the reason; it is left out of every count. `momentum.charts` makes the chart file for listed stocks that never were on the watchlist.
- Sectors & Groups: "Biggest movers" = the 5 groups that gained and lost most in 10 trading days (average of the first three checks). For spotting changes only; never tested as a buy signal.
- Decided against: an RRG page, a Top 50 by market cap list, a drop-down Watchlist menu.

## 1 Jan 2027: biotech, PP, EPR, BO and RLD limit tests; new versions of the Colab scripts

All are single Colab runs, 2015 to 31 Dec 2026: `EMA_PCT` at the next open, ATR% 4.0–6.5, gap skip off, breadth ≥ 55%,
10 positions. Shuffled ("typical") results are given where they were run. SPY: about 13.1% a year on price, max drawdown −33.7%.

### Biotech stays excluded

| Signal | Without biotech | With biotech |
|---|---|---|
| Hill (RLD) | 19.33%, max DD −27.6% | 13.37%, max DD −33.4% |
| LP | 12.64%, max DD −30.9% | 6.64%, max DD −40.2% |
| EPR | 13.10%, max DD −29.7% | 12.27%, max DD −32.1% |

- Rule set before the LP and Hill runs: allow biotech only if both were clearly better. Both were clearly worse.
- Part of the gap is the order of trades: Hill's typical result without biotech is about 16.5%, not 19.33%. But all three
  fell, and Hill and LP with biotech are below their shuffled ranges without it (Hill 14–18.5%, LP 10–13%).
- The reason is clear too: trial results can move a stock a long way overnight, and a stop cannot prevent that.
- Do not test other industries one by one. With enough tries, one will look good by luck.
- **Known mismatch, not fixed:** the live page does not exclude biotech (`SECTOR_EXCLUSION` is blank), so it can show LP
  and RLD marks on stocks the backtest never buys. Offered to the owner: remove those marks, keep the stocks listed.

### PP and BO failed, EPR passed but is not traded

Bar for all three, set before the runs: CAGR at least 12%, max drawdown no deeper than −32%.

| Signal | CAGR | Max DD | 2015–2020 / 2021–2026 | 2022–2026 | Average positions |
|---|---|---|---|---|---|
| PP | 2.70% | −32.4% | 5.0% / 0.3% | 3.1% | 3.1 |
| BO | 9.13% | −27.6% | 11.6% / 6.6% | 7.2% | 6.3 |
| **EPR** | **13.10%** | −29.7% | 7.3% / 18.8% | 11.0% | 5.6 |
| Hill, for comparison | 19.33% | −27.6% | 23.5% / 15.3% | 7.6% | |

- **PP:** dropped. 2020 (+30%) made nearly all of its gain. Do not tune its settings: only 473 trades.
- **EPR:** about level with LP and with SPY. 2021 (+67%) did much of it; the other 11 years made about 9% a year.
- **BO:** dropped. 2020 (+60%) carried it; the other 11 years made about 5% a year. Raising the ATR% minimum from 3.5 to
  4.0 did not help it (10.86% before), a small warning that 4.0 is not a general improvement.
- Five entry signals have now been tried with this exit. Do not add more: one will look good by luck.

### RLD and EPR in one account: failed, RLD alone is better

Own simulator on the two logs, same-day order shuffled 400 times. It understates drawdowns (RLD −16% here, −27.6% in
Script 3), so compare rows only with each other. One position per stock, 5 new trades a day. Bar, set before the run:
at least 1 point a year above RLD alone, drawdown no more than 2 points deeper.

| Account | Typical CAGR (5–95%) | Typical max DD | 2022–2026 |
|---|---|---|---|
| **RLD alone** | **16.3%** (13.7–18.4%) | −16% | 8.9% |
| RLD first, EPR fills empty slots | 15.3% (13.3–17.5%) | −21% | 11.9% |
| Both mixed equally | 14.1% (11.2–17.1%) | −22% | 9.8% |
| EPR alone | 12.8% (11.3–14.2%) | −23% | 11.6% |

- Average positions only rose from 5.9 to 6.6, because both fire on the same days. Monthly returns correlate 0.78.
- EPR's 13.1% was not a lucky order, but only 38% of its shuffles beat SPY's 13.1%.
- RLD without its 10 best trades: 10.4%.

### Maximum ATR × SMA50 of 2.0 for RLD: failed, stays at 5

Asked after QLYS looked too extended. 7.92% a year, max drawdown −30.5%, 751 trades, against 19.33% and −27.6%.
Shuffled: no maximum 16.6%, 4.0 13.3%, 3.0 13.3%, 2.5 14.6%, 2.0 8.1%. Removing the same number of trades at random also
gave 8.1%, so the limit only removes trades; it does not pick out bad ones. A trade: up to 2.0 +2.2%, above 2.0 +2.7%.

### Maximum ATR × EMA20 of 2.5 for RLD: failed, stays at 1.9

Asked because 1.5–1.9 was the best band in the 1.9 log (+5.3% a trade, against +1.0% to +2.4% below it). Bar: typical CAGR
at least 17.3%, drawdown no deeper than about −30%.

| Maximum | Script 3 | Max DD | Typical (600 shuffles) | Without 10 best |
|---|---|---|---|---|
| **1.9** | 19.33% | −27.6% | **16.2%** | 10.4% |
| 2.5 | 17.29% | −26.6% | 12.6% | 8.4% |

- On the 2.5 log our simulator is 2.4 points a year below Script 3, more than usual. Adding that back still fails.
- A trade, in the 2.5 log: up to 1.9 +2.7% (1,390), 1.9–2.2 +1.1% (204), 2.2–2.5 −0.3% (140). The drop just above 1.9
  suggests the good 1.5–1.9 band was partly luck, so do not use it to rank signals.
- By ATR × SMA50 and ATR% at the signal, 2021–2026 averages are close in every band (+0.6% to +1.7%). No change.
- **RLD's limits are settled. No more tuning.**

**Repeat RLDs** (3-year replay, a trade): first +2.4% (1,062), repeat within 10 days +1.0% (322), within 5 days +2.0%
(193). Too close to call; no rule added.

### Colab scripts now in use (not in this repo)

- **Script 2B v3.2.0:** `SIGNAL_MODE` is `"HILL"`, `"LP"`, `"EPR"` or `"BO"`. It replaces Scripts 2C, 2D and all older 2B versions.
  BO and EPR trades matched the old 2D and 2C exactly. Removed: PP, the QQQ, month and ADR filters, hard stop, profit cap, `EMA_ONLY` and
  `ATR_TRAIL`. Trades matched v2.12.0 exactly in nine setups here, and v3.0.0 gave the owner 19.3% again in Colab.
- **Script 3 v2.0.0:** reads the new files and prints the settings of the run above its results.
- **One Excel file per run**, such as `HILL_EMApct_2027-01-01_2045.xlsx`: Settings (changes from normal in yellow), Trades,
  Results. Colab deletes it when the session ends, so it must be downloaded.
