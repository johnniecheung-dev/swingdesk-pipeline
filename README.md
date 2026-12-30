# Momentum pipeline

This runs every weekday after the US close on GitHub Actions (free). It does five steps in order:

1. **Download.** Gets daily bars from Yahoo for every listed ticker in `company_profile`. It downloads only the days after the last stored day (like the original Colab script); a ticker that failed or came back blank is caught up on the next run. After a missed night, each missing day is asked for separately, because Yahoo can leave the latest close blank in a multi-day request. The upload stops only if fewer than 97% of tickers have a good bar.
2. **Upload.** Loads them into BigQuery: staging table, MERGE, `days_of_history`, RS and RS 3M.
3. **Breadth.** Builds the Market Monitor data (`docs/data.json`).
4. **Watchlist.** Builds the watchlist and chart data (`docs/watchlist_data.js`).
5. **Website.** Publishes `docs/` to GitHub Pages.

The run stops without changing the website in these cases:

- it is a weekend or holiday (no new SPY bar)
- fewer than 97% of tickers downloaded
- SPY is missing
- breadth and watchlist come out on different dates
- any step fails

Each run's **Summary** page on GitHub shows the full report:

- download counts and failed tickers
- **possible splits**, flagged only; nothing is changed
- possibly delisted tickers
- duplicate rows
- the breadth regime
- watchlist counts and missing earnings dates
- how many stocks have an upcoming earnings date (table `market_data.upcoming_earnings`, refreshed each full run)
- how many market caps were saved (table `market_data.market_cap_daily`, one row per stock per trading day; past days can't be filled in later)

Possible splits are also appended to the BigQuery table `market_data.split_flags`.

## Files

| File | What it is |
|---|---|
| `run_daily.py` | Runs the steps in order and writes the report |
| `pipeline/config.py` | **All settings**, such as RS threshold, ATR%, signal rules, regime thresholds and the download pace |
| `pipeline/download.py` | Yahoo download (your `script1_download.py`, fixed) |
| `pipeline/upload.py` | BigQuery upload (your PHASE 2 script, fixed) |
| `pipeline/splits.py` | Split report |
| `pipeline/breadth.py` | Breadth v2.8 logic, without the PNG |
| `pipeline/watchlist.py` | Watchlist logic, without the PDF |
| `pipeline/history.py` | Historical watchlist: `watchlist_daily` table, 24-month rebuild, Day menu files |
| `pipeline/market_cap.py` | Market cap and shares outstanding of every listed stock, saved each full run |
| `pipeline/page_only.py` | Fast publish of page changes, reusing the data already on the website |
| `docs/` | The website: `index.html` (Market Monitor: breadth and regime), `watchlist.html` and `sectors.html` (sector trend, group strength and industry breakdown) |
| `.github/workflows/daily.yml` | The schedule |
| `tests/test_offline.py` | Checks on made-up data; needs no BigQuery or Yahoo |

## One-time setup

### 1. GitHub account and repository

1. Sign up at https://github.com with the free plan, and turn on two-factor sign-in (Settings → Password and authentication).
2. Create a new repository, for example `swingdesk-pipeline`.
   - **Public** gives free GitHub Pages. Anyone can read the code and the website data, but your key stays secret either way.
   - **Private** needs a paid plan for Pages. See "Private repository" below.
3. Upload these files to it, keeping the folders.

### 2. Google Cloud sign-in (no key file)

Your organisation blocks service-account key files, so GitHub signs in with
Workload Identity Federation: Google trusts runs from this repository only.

1. Service account `github-pipeline` with roles **BigQuery Job User** and **BigQuery Data Editor**.
2. In the Google Cloud console click the **Cloud Shell** icon (`>_`, top right) and run the
   commands in `setup/gcp_wif.sh` (paste the whole file). It prints a line starting `projects/…`.
3. GitHub: repo → **Settings → Secrets and variables → Actions → Variables tab → New repository variable**
   - Name: `GCP_WIF_PROVIDER`
   - Value: the `projects/…/providers/swingdesk` line printed in step 2 (not a secret).

### 3. Turn on GitHub Pages

Repo → **Settings → Pages → Build and deployment → Source: GitHub Actions**.

### 4. First run (safe test)

Repo → **Actions → Daily pipeline → Run workflow**:

1. Choose `dry-run` first. It downloads and reports but writes nothing to BigQuery, and it rebuilds the website from data already stored.
2. Check the run's Summary page.
3. Then run `full` once by hand.
4. The schedule runs at **9:15pm New York, Monday–Friday**, all year (two UTC triggers; only the one matching New York's daylight-saving clock goes ahead). That is 11:15am, 12:15pm or 1:15pm Sydney, depending on daylight saving in both cities. GitHub often starts it 40 minutes or more late.

The website address is then `https://<your-user>.github.io/<repo>/`.

### Publishing a page change quickly

After changing only the page files (`docs/*.html`), run the workflow with **page-only**. It copies the data
already on the website, checks it is complete, and publishes it with the new pages. Nothing is recalculated.
Use **site-only** when a change needs new numbers (anything in `pipeline/`).

## Group strength (Sectors & Groups page)

- Every run measures all listed stocks by `company_profile.specialty` (`pipeline/groups.py` → `docs/history/groups.json`):
  share above EMA20, above SMA50, with the RS line above its 21-day EMA, and the median 1-month return vs SPY.
- Leading = all four pass, Mixed = 2 or 3, Lagging = 0 or 1. The median RS rating is shown for
  context and is not part of the label. Settings: `GROUP_*` in `pipeline/config.py`. The labels are a
  guide to where to look; they have not been backtested.
- Default order: number of checks passed, then 1-month return vs SPY.
- If this step fails, the run carries on and the page hides the table. **group-strength** runs it read-only.

## Watchlist: liquidity

- A stock needs a 20-day average dollar volume (close × volume) of at least `DOLLAR_VOL_MIN` ($8M).
  Under `DOLLAR_VOL_CAUTION` ($20M) the page shows it in amber. These levels are judgement, not backtested.
- Both settings are in `pipeline/config.py`.
- The Group column shows the group's Leading / Mixed / Lagging label, on today's list only.
- Days already saved keep their stocks; **watchlist-backfill** rebuilds the backfilled ones with these rules.
  The study modes (`lp-study`, `portfolio-test`, …) do not use them.

## Historical watchlist (Day menu)

- Every run saves that day's watchlist to the BigQuery table `market_data.watchlist_daily` (source = `live`).
- **One-off:** Actions → Daily pipeline → Run workflow → **watchlist-backfill** rebuilds the last 24 months
  from stored prices (source = `backfill`; days with live rows are kept). Re-run it any time, e.g. after
  fixing price data; it replaces only the backfill rows.
- The watchlist page gets a **Day** menu. A past day shows that day's list; clicking a stock shows its chart
  to today with a dashed line on the chosen day. Past earnings dates come from `historical_earnings`.
- Rebuilt days use today's rules over stored prices, so they can differ slightly from what the live page showed.

## Private repository

Choose one:

- **Cloudflare Pages** (free with a private repo): connect the repo and set the output folder to `docs`. This needs a small workflow change to commit the data files.
- **Keep the Claude artifact.** It can only be updated by Claude, so it would not update automatically.

## Run it on your own computer (optional)

```
pip install -r requirements.txt
gcloud auth application-default login
python run_daily.py --no-write-bq     # safe: nothing written to BigQuery
python tests/test_offline.py          # no BigQuery needed
```

## Housekeeping

- Delete `market_data.stock_daily_metrics_backup_20261222` once you are happy, about a week after 22 Dec 2026.
- Free GitHub Actions limits: unlimited minutes on a public repo, and 2,000 minutes per month on a private one. One run takes about 15–25 minutes.
- BigQuery: a run reads about 1–2 GB, well inside the free 1 TB per month.
