"""Trial run (read-only): which report dates could be added to historical_earnings, and which rows are repeated.

  python -m pipeline.earnings_backfill

Nothing is written. For every listed stock with missing report dates (see earnings_coverage) it asks Yahoo for
the full list of reports. A past date is proposed only if the table has no date for that stock within
NEAR days, so a date that merely moved by a day is not added twice. Upcoming dates are counted, not proposed.
The log also holds the proposed rows (gzip + base64, lines starting EBF) so that exactly what was reviewed
can be written later.
"""
import base64
import gzip
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import config as C
from . import earnings_coverage as E
from .report import Report

NEAR = 10                                        # days
CONTROL = ["AAPL", "NVDA", "MSFT", "JPM", "WMT", "CRM"]     # well covered: shows whether Yahoo answers, and how dates compare
NO_REPORTS = {"PHYS", "PSLV", "CEF", "EVT", "STRC", "FULTP", "DUKU", "NOVTU"}   # funds, preferreds, notes
COLS = ["eps_estimate", "reported_eps", "surprise_pct"]


def fetch_one(ticker):
    """Yahoo's reports for one ticker: ticker, ts (New York time) and COLS. None = nothing came back."""
    import yfinance as yf
    time.sleep(random.uniform(0.3, 0.9))
    df = yf.Ticker(ticker).get_earnings_dates(limit=100)
    if df is None or df.empty:
        return None
    if "Event Type" in df:
        df = df[df["Event Type"] == "Earnings"]
    num = lambda c: pd.to_numeric(df[c], errors="coerce").to_numpy(float) if c in df else np.nan   # noqa: E731
    return pd.DataFrame({"ticker": ticker, "ts": pd.DatetimeIndex(df.index).tz_convert("America/New_York"),
                         "eps_estimate": num("EPS Estimate"), "reported_eps": num("Reported EPS"),
                         "surprise_pct": num("Surprise(%)")})


def fetch(tickers, one=fetch_one, pause=45):
    """({ticker: frame}, {ticker: last error or 'nothing returned'}). Two passes; the second one is slower."""
    got, bad = {}, {}

    def safe(t):
        try:
            x = one(t)
            return t, x, None if x is not None and len(x) else "nothing returned"
        except Exception as ex:
            return t, None, f"{type(ex).__name__}: {str(ex)[:80]}"
    todo = list(tickers)
    for workers in (3, 1):
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for t, x, err in ex.map(safe, todo):
                if err:
                    bad[t] = err
                else:
                    got[t] = x
                    bad.pop(t, None)
        todo = [t for t in todo if t in bad]
        if not todo:
            break
        if workers > 1:
            time.sleep(pause)
    return got, bad


def compare(yahoo, stored, today):
    """yahoo: rows from fetch; stored: ticker, ed. Adds date and 'off' (days to the nearest stored date)."""
    y = yahoo.copy()
    y["date"] = pd.to_datetime(y["ts"]).dt.tz_localize(None).dt.normalize()
    y = y.sort_values(["ticker", "date"]).drop_duplicates(["ticker", "date"])
    have = {t: np.sort(x.to_numpy("datetime64[D]")) for t, x in stored.dropna(subset=["ticker", "ed"]).groupby("ticker")["ed"]}

    def off(t, d):
        h = have.get(t)
        if h is None:
            return np.nan
        k = (h - np.datetime64(d, "D")).astype("timedelta64[D]").astype(int)
        return int(k[np.abs(k).argmin()])
    y["off"] = [off(t, d) for t, d in zip(y["ticker"], y["date"])]
    y["past"] = y["date"] <= pd.Timestamp(today)
    y["new"] = y["past"] & ~(y["off"].abs() <= NEAR)
    return y.reset_index(drop=True)


def repeats(rows):
    """One row per (ticker, day) stored more than once. rows: ticker, ts, ed and COLS."""
    x = rows[rows.duplicated(["ticker", "ed"], keep=False)].copy()
    if x.empty:
        return pd.DataFrame(columns=["ticker", "ed", "rows", "identical", "same_figures"])
    x["ts"] = x["ts"].astype(str)
    g = x.groupby(["ticker", "ed"])
    one = lambda c: g[c].nunique(dropna=False)            # noqa: E731
    fig = pd.concat([one(c) for c in COLS], axis=1).max(axis=1) == 1
    return pd.DataFrame({"rows": g.size(), "identical": fig & (one("ts") == 1), "same_figures": fig}).reset_index()


def main(argv, one=fetch_one, pause=45):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    prof_all, earn, bars = E.load(client, today)
    prof = E.listed(prof_all)
    cov = E.classify(prof, bars, earn, today)
    short = cov[cov["group"].isin(E.GROUPS[:4]) & ~cov["ticker"].isin(NO_REPORTS)]
    got, bad = fetch(CONTROL + [t for t in short["ticker"] if t not in CONTROL], one, pause)
    if sum(t in got for t in CONTROL) < len(CONTROL) / 2:
        rep.error(f"Yahoo did not answer for the control stocks: {bad}")
        rep.write()
        return 1
    y = compare(pd.concat(got.values(), ignore_index=True), earn, today)
    new = y[y["new"] & y["ticker"].isin(short["ticker"])]

    rep.section("Backfill trial run (nothing written)", [
        f"{len(short):,} stocks with missing report dates; Yahoo answered for "
        f"{int(short['ticker'].isin(got).sum()):,}, not for {int((~short['ticker'].isin(got)).sum()):,}.",
        f"{len(new):,} past dates would be added, for {new['ticker'].nunique():,} stocks "
        f"({int((new['date'] >= E.START).sum()):,} of them since {E.START:%Y-%m-%d}).",
        f"{y[~y['past']]['ticker'].nunique():,} of the stocks asked also have an upcoming date at Yahoo."])
    c = y[y["past"] & y["off"].notna()].copy()
    c["days from the stored date"] = pd.cut(c["off"], [-1e9, -NEAR - 1, -2, -1, 0, 1, NEAR, 1e9], labels=[
        "none near", "2–10 earlier", "1 earlier", "same day", "1 later", "2–10 later", "none near "])
    c["set"] = np.where(c["ticker"].isin(CONTROL), "control stocks", "stocks with holes")
    rep.table("How Yahoo's past dates compare with the stored ones (stored minus Yahoo)",
              pd.crosstab(c["days from the stored date"], c["set"]).reset_index())
    after = E.classify(prof, bars, pd.concat([earn[["ticker", "ed"]], new[["ticker", "date"]].rename(
        columns={"date": "ed"})]), today)
    m = short[["ticker", "group"]].merge(after[["ticker", "group", "holes", "dollars_m"]], on="ticker", suffixes=("", "_after"))
    rep.table("Before and after (stocks)", pd.crosstab(m["group"], m["group_after"]).reset_index())
    left = m[m["group_after"] != "complete"].sort_values("dollars_m", ascending=False)
    rep.section(f"Still short of dates afterwards ({len(left)})", [", ".join(left["ticker"])])
    rep.section(f"Yahoo returned nothing ({len(bad)})", [", ".join(f"{t} ({e})" for t, e in sorted(bad.items()))])

    hours = earn["ts"].dt.tz_convert("America/New_York").dt.hour.value_counts().sort_index()
    rep.table("Stored time of day, New York", hours.rename_axis("hour").reset_index(name="rows"))
    d = repeats(earn)
    rep.section("Repeated rows in the table", [
        f"{len(d):,} stock-days are stored more than once; {int((d['rows'] - 1).sum()):,} rows are extra.",
        f"Every column identical: {int(d['identical'].sum()):,} stock-days. Same figures, other time: "
        f"{int((d['same_figures'] & ~d['identical']).sum()):,}. Different figures: {int((~d['same_figures']).sum()):,}."])
    odd = d[~d["same_figures"].astype(bool)].head(15)[["ticker", "ed"]]
    rep.table("Repeated with different figures, examples", earn.merge(odd, on=["ticker", "ed"])
              .sort_values(["ticker", "ts"]).astype(str), max_rows=40)
    s = earn.drop_duplicates(["ticker", "ed"]).sort_values(["ticker", "ed"])
    near = s.groupby("ticker")["ed"].diff().dt.days
    rep.section("Two dates within 10 days of each other", [
        f"{int((near <= NEAR).sum()):,} cases, {int((near == 1).sum()):,} of them one day apart. Left alone."])
    other = earn[~earn["ticker"].isin(prof_all["ticker"])].groupby("ticker")["ed"].agg(["size", "max"])
    rep.table("Tickers in the earnings table but not in company_profile (old names?)",
              other.sort_values("max", ascending=False).reset_index(), max_rows=150)
    rep.write()
    out = new.assign(ts=new["ts"].astype(str))[["ticker", "ts", *COLS]]
    b = base64.b64encode(gzip.compress(out.to_csv(index=False).encode())).decode()
    for k in range(0, len(b), 4000):
        print("EBF " + b[k:k + 4000])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
