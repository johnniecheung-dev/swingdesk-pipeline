# Momentum pipeline

This runs every weekday after the US close on GitHub Actions (free). It does five steps in order:

1. **Download.** Gets daily bars from Yahoo for every listed ticker in `company_profile`. It re-downloads the last 5 stored trading days each time.
2. **Upload.** Loads them into BigQuery: staging table, MERGE, `days_of_history`, RS and RS 3M.
3. **Breadth.** Builds the Momentum Breadth Dashboard data (`docs/data.json`).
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
| `docs/` | The website: `index.html` (breadth) and `watchlist.html` |
| `.github/workflows/daily.yml` | The schedule |
| `tests/test_offline.py` | Checks on made-up data; needs no BigQuery or Yahoo |

## One-time setup

### 1. GitHub account and repository

1. Sign up at https://github.com with the free plan, and turn on two-factor sign-in (Settings → Password and authentication).
2. Create a new repository, for example `swingdesk-pipeline`.
   - **Public** gives free GitHub Pages. Anyone can read the code and the website data, but your key stays secret either way.
   - **Private** needs a paid plan for Pages. See "Private repository" below.
3. Upload these files to it, keeping the folders.

### 2. Google Cloud service account (the key GitHub uses for BigQuery)

In the Google Cloud console, open project `project-e9d2fd10-2f46-46e8-b18`:

1. Go to **IAM & Admin → Service Accounts → Create service account** and name it `github-pipeline`.
2. Give it these roles:
   - **BigQuery Job User**, on the project.
   - **BigQuery Data Editor**. To keep it narrow, grant this on the `market_data` dataset only: BigQuery → `market_data` → Sharing → Permissions → Add principal.
3. Open the service account → **Keys → Add key → JSON**. A file downloads.
   - If key creation is blocked by an organisation policy, use Workload Identity Federation instead.
4. In GitHub, open the repo → **Settings → Secrets and variables → Actions → New repository secret**:
   - Name: `GCP_SA_KEY`
   - Value: paste the whole JSON file contents.
   - Then delete the downloaded file from your computer.

   Never paste this key into a chat, an email or a file in the repository.

### 3. Turn on GitHub Pages

Repo → **Settings → Pages → Build and deployment → Source: GitHub Actions**.

### 4. First run (safe test)

Repo → **Actions → Daily pipeline → Run workflow**:

1. Choose `dry-run` first. It downloads and reports but writes nothing to BigQuery, and it rebuilds the website from data already stored.
2. Check the run's Summary page.
3. Then run `full` once by hand.
4. Turn on the schedule: edit `.github/workflows/daily.yml` and remove the `#` from the three `schedule` lines. It then runs at 04:00 UTC Tuesday–Saturday: 11:00pm New York after each weekday session in winter, midnight in summer (GitHub schedules are UTC only and don't follow daylight saving). That is 3pm Sydney in summer and 2pm in winter.

The website address is then `https://<your-user>.github.io/<repo>/`.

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
