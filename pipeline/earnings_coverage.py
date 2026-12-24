"""Read-only: which listed stocks lack report dates in historical_earnings.

  python -m pipeline.earnings_coverage

Nothing is written. Every ticker in company_profile that isn't marked delisted (indexes left out) is put
in one group. Companies report about every 91 days, so 150 days without a report counts as a hole
(230 for a stock that normally reports twice a year). Checked from START, or the stock's first price bar.
The log also holds one line of data per stock (gzip + base64, lines starting ECOV).
"""
import base64
import gzip
import sys

import numpy as np
import pandas as pd

from . import config as C
from .history import EARNINGS_TABLE
from .report import Report

START = pd.Timestamp("2020-07-01")
RECENT_DAYS = 730
QUARTER, HOLE = 91, 150
GROUPS = ["no dates at all", "nothing recent", "holes in last 2 years", "older holes only", "complete",
          "new listing", "no prices"]


def missing(points, step):
    """[(from, to, number of reports probably missing)] between consecutive dates in points."""
    limit = HOLE if step == QUARTER else 230
    return [(a, b, max(1, int(round((b - a).days / step)) - 1))
            for a, b in zip(points, points[1:]) if (b - a).days > limit]


def classify(prof, bars, earn, today):
    """One row per listed ticker. prof: ticker, company_name, sector, industry; bars: ticker, first_bar,
    last_bar, dollars; earn: ticker, ed."""
    today = pd.Timestamp(today)
    dates = {t: sorted(set(pd.to_datetime(x))) for t, x in earn.dropna(subset=["ticker", "ed"]).groupby("ticker")["ed"]}
    m = prof.merge(bars, on="ticker", how="left")
    rows = []
    for r in m.itertuples():
        ed = dates.get(r.ticker, [])
        past, ahead = [d for d in ed if d <= today], [d for d in ed if d > today]
        first = pd.Timestamp(r.first_bar) if pd.notna(r.first_bar) else None
        gaps = np.diff([d.toordinal() for d in past]) if len(past) > 4 else np.array([QUARTER])
        step = 182 if np.median(gaps[gaps > 10] if (gaps > 10).any() else [QUARTER]) > 150 else QUARTER
        holes, tail = [], []
        if first is None:
            group = "no prices"
        elif not past:
            group = "new listing" if (today - first).days <= HOLE else "no dates at all"
            if group == "no dates at all":
                start = max(START, first)
                tail = [(start, today, max(1, (today - start).days // QUARTER))]
        else:
            start = max(START, first)
            inside = [d for d in past if d >= start]
            holes = missing([start] + inside, step)
            tail = missing([inside[-1] if inside else start, today], step)
            recent = [h for h in holes if h[1] > today - pd.Timedelta(days=RECENT_DAYS)]
            group = ("nothing recent" if tail else "holes in last 2 years" if recent
                     else "older holes only" if holes else "complete")
        rows.append({
            "ticker": r.ticker, "company": r.company_name, "sector": r.sector, "industry": r.industry,
            "group": group, "dates": len(past), "first_report": past[0].date() if past else None,
            "last_report": past[-1].date() if past else None, "next_report": ahead[0].date() if ahead else None,
            "probably_missing": sum(h[2] for h in holes + tail), "twice_a_year": step != QUARTER,
            "holes": "; ".join(f"{a:%Y-%m-%d} to {b:%Y-%m-%d}" for a, b, _ in holes + tail),
            "first_bar": None if first is None else first.date(),
            "dollars_m": None if pd.isna(r.dollars) else round(r.dollars / 1e6, 1)})
    return pd.DataFrame(rows)


def renamed(prof_all, cov, earn):
    """Listed stocks short of dates whose company also appears under another ticker that has dates."""
    n = earn.dropna(subset=["ticker", "ed"]).groupby("ticker")["ed"].agg(["size", "max"])
    a = cov[~cov["group"].isin(["complete", "no prices"])][["ticker", "company"]]
    b = prof_all[["ticker", "company_name"]].rename(columns={"ticker": "other", "company_name": "company"})
    x = a[a["company"].notna()].merge(b, on="company")
    x = x[(x["ticker"] != x["other"]) & x["other"].isin(n.index)]
    return x.assign(dates=x["other"].map(n["size"]), last=x["other"].map(n["max"])).reset_index(drop=True)


def profile(client):
    return client.query(f"""SELECT ticker, company_name, sector, industry, COALESCE(delisted, FALSE) AS delisted
                            FROM `{C.PROFILE_TABLE}`""").to_dataframe().drop_duplicates("ticker")


def load(client, today):
    """(every company_profile row, every historical_earnings row, first/last bar and dollars per ticker)"""
    q = lambda sql: client.query(sql).to_dataframe()      # noqa: E731
    prof = profile(client)
    earn = q(f"""SELECT ticker, earnings_date AS ts, DATE(earnings_date) AS ed, eps_estimate, reported_eps, surprise_pct
                 FROM `{EARNINGS_TABLE}` WHERE earnings_date >= TIMESTAMP('1990-01-01')""")
    earn["ed"] = pd.to_datetime(earn["ed"])
    bars = q(f"""SELECT ticker, MIN(date) AS first_bar, MAX(date) AS last_bar,
                        AVG(IF(date >= DATE '{today - pd.Timedelta(days=45):%Y-%m-%d}', close * volume, NULL)) AS dollars
                 FROM `{C.PRICE_TABLE}` WHERE date >= DATE '2000-01-01' GROUP BY ticker""")
    bars["dollars"] = pd.to_numeric(bars["dollars"], errors="coerce").astype(float)
    return prof, earn, bars


def listed(prof):
    return prof[~prof["delisted"].astype(bool) & (prof["sector"].fillna("") != "Index")
                & ~prof["ticker"].str.startswith("^")].drop(columns="delisted")


def main(argv):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    q = lambda sql: client.query(sql).to_dataframe()      # noqa: E731
    cols = q(f"""SELECT table_name, column_name, data_type, is_nullable
                 FROM `{C.PROJECT}.{C.DATASET}.INFORMATION_SCHEMA.COLUMNS`
                 WHERE table_name IN ('historical_earnings', 'company_profile')
                 ORDER BY table_name, ordinal_position""")
    prof_all, earn, bars = load(client, today)
    prof = listed(prof_all)
    cov = classify(prof, bars, earn, today)

    rep.section("Earnings-date coverage", [
        f"{len(cov):,} listed stocks; {len(earn):,} rows for {earn['ticker'].nunique():,} tickers in "
        f"historical_earnings, {earn['ed'].min():%Y-%m-%d} to {earn['ed'].max():%Y-%m-%d}.",
        f"{len(earn) - len(earn.drop_duplicates(["ticker", "ed"])):,} rows repeat a stock and day.",
        f"{int(cov['next_report'].notna().sum()):,} listed stocks have an upcoming date."])
    rep.table("Columns", cols, max_rows=80)
    rep.table("Groups", pd.DataFrame([{
        "group": g, "stocks": len(x), "trading $20M+ a day": int((x["dollars_m"] >= 20).sum()),
        "reports probably missing": int(x["probably_missing"].sum()),
        "with an upcoming date": int(x["next_report"].notna().sum())}
        for g in GROUPS for x in [cov[cov["group"] == g]]]))
    e = earn[["ticker", "ed"]].dropna().drop_duplicates()
    e = e[e["ticker"].isin(cov["ticker"]) & (e["ed"] >= START - pd.Timedelta(days=730))]
    rep.table("Listed stocks with a report, by quarter", e.groupby(e["ed"].dt.to_period("Q").astype(str))["ticker"]
              .nunique().rename_axis("quarter").reset_index(name="stocks"))
    none = cov[cov["group"] == "no dates at all"]
    rep.table("No dates at all, by industry", none.fillna({"sector": "?", "industry": "?"})
              .groupby(["sector", "industry"]).size().sort_values(ascending=False).reset_index(name="stocks"))
    rep.table("Same company under another ticker", renamed(prof_all, cov, earn), max_rows=100)
    for g in GROUPS[:3]:
        x = cov[(cov["group"] == g) & (cov["dollars_m"] >= 20)].sort_values("dollars_m", ascending=False)
        rep.section(f"{g}, $20M+ a day ({len(x)})", [", ".join(x["ticker"])])
    rep.write()
    b = base64.b64encode(gzip.compress(cov.to_csv(index=False).encode())).decode()
    for k in range(0, len(b), 4000):
        print("ECOV " + b[k:k + 4000])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
