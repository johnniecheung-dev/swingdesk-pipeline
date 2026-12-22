"""Daily pipeline: download → upload → breadth → watchlist → website files.

  python run_daily.py                 full run (what GitHub Actions runs)
  python run_daily.py --no-write-bq   download and report only; nothing is written to BigQuery
                                      (website files are rebuilt from what is already stored)
  python run_daily.py --site-only     skip download/upload; rebuild the website files from BigQuery

Exit codes: 0 = success or nothing to do; 1 = stopped by a safety check or an error.
If any step fails, the website files are left untouched, so breadth and watchlist
always stay on the same date.
"""
import argparse
import os
import sys
import tempfile

import pandas as pd
from google.cloud import bigquery

from pipeline import config as C
from pipeline import breadth, download, splits, upload, watchlist
from pipeline.report import Report


def duplicate_tickers(client):
    df = client.query(f"""
        SELECT ticker, COUNT(*) - COUNT(DISTINCT date) AS extra_rows
        FROM `{C.PRICE_TABLE}`
        WHERE date >= DATE_SUB(CURRENT_DATE(), INTERVAL 1000 DAY)
        GROUP BY ticker HAVING extra_rows > 0
        ORDER BY extra_rows DESC
    """).to_dataframe()
    return df


def write_site(files):
    """Write all website files, or none: each goes to a temp file first, then is swapped in."""
    os.makedirs(C.SITE_DIR, exist_ok=True)
    temps = []
    for name, text in files.items():
        fd, tmp = tempfile.mkstemp(dir=C.SITE_DIR, prefix=".tmp-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        temps.append((tmp, os.path.join(C.SITE_DIR, name)))
    for tmp, final in temps:
        os.replace(tmp, final)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-write-bq", action="store_true")
    ap.add_argument("--site-only", action="store_true")
    ap.add_argument("--end-date", default=None, help="YYYY-MM-DD; default today (New York)")
    args = ap.parse_args()

    rep = Report()
    client = bigquery.Client(project=C.PROJECT)
    today_ny = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    end_date = pd.Timestamp(args.end_date) if args.end_date else today_ny

    try:
        if not args.site_only:
            # ── 1. Download ──────────────────────────────────────────────
            dl = download.run(client, end_date=args.end_date)
            if dl.status == "no_new_day":
                rep.section("Nothing to do", [dl.message, "Nothing was uploaded or published."])
                rep.write()
                return 0

            n_ok = dl.prices["ticker"].nunique()
            rep.section("Download", [
                f"Window: {dl.start_date.date()} → {dl.latest_date.date()} "
                f"(last {C.REDOWNLOAD_TRADING_DAYS} stored trading days re-downloaded)",
                f"Tickers: {n_ok:,} downloaded, {len(dl.failed):,} failed, "
                f"of {dl.attempted:,} listed ({len(dl.stale):,} were already stale before this run)",
                f"Success rate: {dl.success_rate:.1%} (minimum {C.MIN_SUCCESS_RATE:.0%})",
                f"Rows: {len(dl.prices):,}",
            ])
            if dl.backfilled:
                rep.table("Backfilled (gap or no history before this run)",
                          pd.DataFrame([(t, v["from"] or "no history", v["rows"])
                                        for t, v in sorted(dl.backfilled.items())],
                                       columns=["ticker", "downloaded from", "rows"]))
            new_failed = {t: r for t, r in dl.failed.items() if t not in dl.stale}
            if new_failed:
                rep.table("Failed tickers (not stale before this run)",
                          pd.DataFrame(sorted(new_failed.items()), columns=["ticker", "reason"]))

            ref_rows = dl.prices[(dl.prices["ticker"] == C.REFERENCE_TICKER)
                                 & (dl.prices["date"] == dl.latest_date.date())]
            if dl.success_rate < C.MIN_SUCCESS_RATE or ref_rows.empty:
                msg = (f"Safety check failed: success rate {dl.success_rate:.1%}"
                       + ("" if not ref_rows.empty else f", {C.REFERENCE_TICKER} missing for "
                                                       f"{dl.latest_date.date()}")
                       + ". Nothing uploaded or published; the next run re-downloads these days.")
                rep.error(msg)
                rep.section("Stopped", [msg])
                rep.write()
                return 1

            # ── Split report (flag only) ─────────────────────────────────
            earliest = pd.Timestamp(min(dl.starts.values())) if dl.starts else dl.start_date
            stored = splits.stored_closes(client, dl.prices["ticker"].unique(),
                                          earliest - pd.Timedelta(days=14))
            flags = splits.detect(dl.prices[["ticker", "date", "close"]], stored, dl.splits, dl.starts)
            rep.table("Possible splits — check before trusting RS", flags,
                      note="Flag only: nothing was adjusted. Fix with your own SQL, then the "
                           "next run re-ranks RS for the re-downloaded days.")
            if not flags.empty:
                rep.warning(f"Possible splits: {', '.join(sorted(flags['ticker'].unique()))}")

            if dl.stale:
                rep.table("Possibly delisted (listed, but no bar in the last "
                          f"{C.STALE_TRADING_DAYS} trading days)",
                          pd.DataFrame([(t, d) for t, d in sorted(dl.stale.items(), key=lambda x: x[0])],
                                       columns=["ticker", "last stored bar"]),
                          note="Report only. Set delisted = TRUE in company_profile if confirmed.")

            # ── 2. Upload ────────────────────────────────────────────────
            if args.no_write_bq:
                rep.section("Upload", ["Skipped (--no-write-bq)."])
            else:
                if not flags.empty:
                    splits.log_to_bigquery(client, flags, today_ny.date())
                stats = upload.run(client, dl.prices)
                rep.section("Upload", [f"{k}: {v}" for k, v in stats.items()])

        # ── Data checks ──────────────────────────────────────────────────
        dups = duplicate_tickers(client)
        if not dups.empty:
            rep.table("Duplicate rows in stock_daily_metrics (counted once by breadth and watchlist)", dups)
            rep.warning(f"{len(dups)} ticker(s) have duplicate (ticker, date) rows")

        orphans = client.query(f"""
            SELECT m.ticker, MAX(m.date) AS last_bar, COUNT(*) AS rows_last_400d
            FROM `{C.PRICE_TABLE}` m
            LEFT JOIN `{C.PROFILE_TABLE}` cp ON m.ticker = cp.ticker
            WHERE m.date >= DATE_SUB(CURRENT_DATE(), INTERVAL 400 DAY) AND cp.ticker IS NULL
            GROUP BY m.ticker ORDER BY last_bar DESC, m.ticker
        """).to_dataframe()
        if not orphans.empty:
            rep.table("Tickers with prices but no company_profile row (left out of breadth and watchlist)",
                      orphans, max_rows=200)

        # ── 3. Breadth ───────────────────────────────────────────────────
        b_json, b_sum = breadth.run(client, f"{end_date:%Y-%m-%d}")
        lines = [f"{k}: {v}" for k, v in b_sum.items()]
        if b_sum["dropped_partial_day"]:
            rep.warning(f"Breadth dropped a partly loaded day: {b_sum['dropped_partial_day']}")
        rep.section("Breadth", lines)

        # ── 4. Watchlist ─────────────────────────────────────────────────
        w_js, w_sum = watchlist.run(client, end_date, set(dups["ticker"]) if not dups.empty else set())
        rep.section("Watchlist", [f"{k}: {v}" for k, v in w_sum.items()])
        if w_sum["earnings_missing"]:
            rep.warning("No upcoming earnings date found for: " + ", ".join(w_sum["earnings_missing"]))

        if b_sum["date"] != w_sum["date"]:
            msg = (f"Breadth ({b_sum['date']}) and watchlist ({w_sum['date']}) are on different "
                   "dates; website not updated.")
            rep.error(msg)
            rep.section("Stopped", [msg])
            rep.write()
            return 1

        # ── 5. Website files (all or nothing) ────────────────────────────
        write_site({"data.json": b_json, "watchlist_data.js": w_js})
        rep.section("Website", [f"Updated {C.SITE_DIR}/data.json and {C.SITE_DIR}/watchlist_data.js "
                                f"for {b_sum['date']}."])
        rep.write()
        return 0

    except Exception as e:
        rep.error(f"{type(e).__name__}: {e}")
        rep.section("Stopped by an error", [f"{type(e).__name__}: {e}",
                                            "Website files were not changed."])
        rep.write()
        raise


if __name__ == "__main__":
    sys.exit(main())
