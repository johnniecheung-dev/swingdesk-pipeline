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
import json
import os
import sys
import tempfile

import pandas as pd
from google.cloud import bigquery

from pipeline import config as C
from pipeline import breadth, download, earnings_upcoming, groups, history, market_cap, momentum, splits, upload, watchlist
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
    temps = []
    for name, text in files.items():
        folder = os.path.dirname(os.path.join(C.SITE_DIR, name))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        temps.append((tmp, os.path.join(C.SITE_DIR, name)))
    for tmp, final in temps:
        os.replace(tmp, final)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-write-bq", action="store_true")
    ap.add_argument("--site-only", action="store_true")
    ap.add_argument("--force-redownload", action="store_true",
                    help="download the last stored day again too, even if there is no new trading day")
    ap.add_argument("--end-date", default=None, help="YYYY-MM-DD; default today (New York)")
    ap.add_argument("--backfill-watchlist", action="store_true",
                    help=f"rebuild the last {C.WL_HISTORY_MONTHS} months of watchlist_daily from stored prices")
    args = ap.parse_args()

    rep = Report()
    client = bigquery.Client(project=C.PROJECT)
    today_ny = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    end_date = pd.Timestamp(args.end_date) if args.end_date else today_ny

    try:
        if not args.site_only:
            # ── 1. Download ──────────────────────────────────────────────
            dl = download.run(client, end_date=args.end_date, force=args.force_redownload)
            if dl.status == "no_new_day":
                rep.section("Nothing to do", [dl.message, "Nothing was uploaded or published."])
                rep.write()
                return 0

            n_ok = dl.n_ok
            n_blank = sum(1 for t in dl.failed if dl.failed[t] == download.BLANK_REASON)
            n_other = len(dl.failed) - n_blank
            rep.section("Download", [
                f"Window: {dl.start_date.date()} → {dl.latest_date.date()} (days after the last stored day, "
                f"{dl.last_stored.date() if dl.last_stored is not None else 'none'}"
                + (", which was downloaded again: full-redownload" if args.force_redownload else "") + ")",
                f"Tickers: {n_ok:,} downloaded, {n_other:,} failed, {n_blank:,} blank (Yahoo sent no close), "
                f"of {dl.attempted:,} listed ({len(dl.stale):,} were already stale before this run)",
                f"Success rate: {dl.success_rate:.1%} (minimum {C.MIN_SUCCESS_RATE:.0%}; failed and blank both count against it)",
                f"Rows: {len(dl.prices):,}",
                "Blank bars left out, by day: "
                + (", ".join(f"{d}: {n:,}" for d, n in dl.blank_dropped.items()) or "none"),
                "Failed or blank tickers are missing that day; the next run downloads their missing days again.",
            ])
            if dl.blank_dropped:
                rep.warning("Yahoo sent bars with no close (left out): "
                            + ", ".join(f"{d}: {n:,}" for d, n in dl.blank_dropped.items()))
            if dl.backfilled:
                rep.table("Caught up (missing days or no history before this run)",
                          pd.DataFrame([(t, v["from"] or "no history", v["rows"])
                                        for t, v in sorted(dl.backfilled.items())],
                                       columns=["ticker", "last stored bar before", "rows"]))
            new_failed = {t: r for t, r in dl.failed.items() if t not in dl.stale}
            if new_failed:
                rep.table("Failed or blank tickers (not stale before this run)",
                          pd.DataFrame(sorted(new_failed.items()), columns=["ticker", "reason"]))

            # Stop only when too many tickers failed or came back blank.
            if dl.success_rate < C.MIN_SUCCESS_RATE:
                msg = (f"Too many failed or blank downloads: {n_ok:,} good of {dl.expected:,} expected "
                       f"({dl.success_rate:.1%}, minimum {C.MIN_SUCCESS_RATE:.0%}; {n_other:,} failed, "
                       f"{n_blank:,} blank). Nothing uploaded or published; the next run tries these days again.")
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
                           "next run re-ranks RS for the downloaded days.")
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
            LEFT JOIN `{C.PROFILE_TABLE}` cp ON m.ticker = REPLACE(cp.ticker, '^', '')   -- ^VIX is stored as VIX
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

        # ── 3b. Upcoming earnings dates (a problem here never stops the run) ──
        if not (args.no_write_bq or args.site_only):
            lines, problem = earnings_upcoming.refresh(client)
            rep.section("Upcoming earnings", lines)
            if problem:
                rep.warning(problem)
        upcoming = earnings_upcoming.stored_dates(client, today_ny)

        # ── 3c. Market caps (a problem here never stops the run) ─────────
        if not (args.no_write_bq or args.site_only):
            lines, problem = market_cap.refresh(client, dl.latest_date)
            rep.section("Market cap", lines)
            if problem:
                rep.warning(problem)
        caps = market_cap.latest(client, b_sum["date"])

        # ── 4. Watchlist ─────────────────────────────────────────────────
        w_js, w_sum, w_rows = watchlist.run(client, end_date, set(dups["ticker"]) if not dups.empty else set(),
                                            upcoming, caps)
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

        # ── 4b. Historical watchlist ─────────────────────────────────────
        day = pd.Timestamp(w_sum["date"])
        if args.no_write_bq:
            rep.section("Watchlist history", ["Today's list not saved (--no-write-bq)."])
        else:
            n = history.save_live(client, w_rows, day)
            rep.section("Watchlist history", [f"Saved {n} rows for {w_sum['date']} to watchlist_daily."])
        if args.backfill_watchlist:
            n_rows, n_days, series = history.backfill(client, day)
            rep.section("Watchlist history backfill",
                        [f"Rebuilt {n_rows:,} rows over {n_days} trading days "
                         f"(last {C.WL_HISTORY_MONTHS} months) into watchlist_daily."])
        since = (day - pd.DateOffset(months=C.WL_HISTORY_MONTHS) - pd.Timedelta(days=10)).normalize()
        table_rows = history.read_table(client, since)
        prices = None
        if not args.backfill_watchlist:
            need = set(table_rows["ticker"]) | {r["Ticker"] for r in w_rows}
            prices, first_day = history.query_prices(client, day)
            _, series = history.compute_all(prices, first_day, only=need)
        h_files, n_charts = history.site_files(table_rows, w_rows, w_sum["date"], series,
                                               market_cap.for_watchlist(client, since), history.company_names(client))
        n_days = len(json.loads(h_files["history/dates.json"])["dates"])
        rep.section("Watchlist history files", [f"{n_days} days, {n_charts} stock charts."])

        # ── 4c. Group strength (a problem here never stops the run) ──────
        g_files, lines, problem = groups.refresh(client, day)
        rep.section("Group strength", lines)
        if problem:
            rep.warning(problem)

        # ── 4d. Momentum 50 (a problem here never stops the run) ─────────
        m_files, lines, problem = momentum.refresh(client, day, {r["Ticker"] for r in w_rows}, caps,
                                            write=not args.no_write_bq)
        c_files, c_lines, c_problem = momentum.charts(m_files, h_files, series, prices, day)
        rep.section("Momentum 50", lines + c_lines)
        for p in (problem, c_problem):
            if p:
                rep.warning(p)

        # ── 5. Website files (all or nothing) ────────────────────────────
        write_site({"data.json": b_json, "watchlist_data.js": w_js, **h_files, **g_files, **m_files, **c_files})
        rep.section("Website", [f"Updated {C.SITE_DIR}/data.json, {C.SITE_DIR}/watchlist_data.js and "
                                f"the watchlist history for {b_sum['date']}."])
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
