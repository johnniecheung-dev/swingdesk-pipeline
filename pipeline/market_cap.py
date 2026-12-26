"""Market cap of every listed stock, one row per stock per trading day, from Yahoo → table market_cap_daily.

  python -m pipeline.market_cap          trial: fetch, check and report; nothing is written
  python -m pipeline.market_cap write    also saves the last stored trading day, then reads it back to check
The nightly run calls refresh(); the watchlist reads the table through latest() and for_watchlist().

Columns: date (the trading day the figure belongs to), ticker, market_cap (US dollars), shares_outstanding.
For companies with several share classes, shares_outstanding often covers one class only while market_cap covers the
whole company (about 270 stocks on 2026-12-24), so don't work out one from the other.
Yahoo only gives the current figure, so past days can't be filled in later: a missed night stays missing.
A figure is kept only if its price is from the day being saved, so a late or daytime run can't save a wrong day.
Saving a day again replaces that day only. Nothing is written when too few stocks have a figure.
"""
import sys
import time

import pandas as pd

from . import config as C
from . import earnings_coverage as E
from .earnings_upcoming import BATCH, NY, quote_batch
from .report import Report

TABLE = f"{C.PROJECT}.{C.DATASET}.market_cap_daily"
HISTORY_TABLE = f"{C.PROJECT}.{C.DATASET}.watchlist_daily"
MIN_SHARE = 0.80            # of listed stocks; below this the day is not saved
LOOKBACK_DAYS = 30          # the watchlist shows a stock's last figure if it is no older than this
COLUMNS = ["date", "ticker", "market_cap", "shares_outstanding"]


def from_quote(q, day):
    """One row from a quote record, or None if it has no usable figure for that day."""
    cap, ts = q.get("marketCap"), q.get("regularMarketTime")
    if not cap or cap <= 0 or not ts or q.get("currency", "USD") != "USD":
        return None
    if pd.Timestamp(ts, unit="s", tz="UTC").tz_convert(NY).date() != day:
        return None
    shares = q.get("sharesOutstanding")
    return {"date": day, "ticker": q["symbol"], "market_cap": int(cap),
            "shares_outstanding": int(shares) if shares and shares > 0 else None, "price": q.get("regularMarketPrice")}


def collect(tickers, day, batch=quote_batch):
    want, rows, silent = set(tickers), {}, 0
    for k in range(0, len(tickers), BATCH):
        answer = batch(tickers[k:k + BATCH])
        silent = 0 if answer else silent + 1
        if silent == 2:                      # each batch was already tried four times
            raise RuntimeError("Yahoo's quote service did not answer")
        for q in answer:
            r = from_quote(q, day)
            if r and r["ticker"] in want:
                rows[r["ticker"]] = r
        time.sleep(0.7 if batch is quote_batch else 0)
    return pd.DataFrame(rows.values(), columns=COLUMNS + ["price"])


def refusal(found, listed, day):
    """Why the result must not be written, or None."""
    if found < MIN_SHARE * listed:
        return f"only {found:,} of {listed:,} listed stocks have a figure for {day} (minimum {MIN_SHARE:.0%})"
    return None


def save(client, table, day):
    """Replaces that day's partition in one step; every other day stays as it is."""
    from google.cloud import bigquery
    f = bigquery.SchemaField
    schema = [f("date", "DATE", "REQUIRED"), f("ticker", "STRING", "REQUIRED"),
              f("market_cap", "INT64", "REQUIRED"), f("shares_outstanding", "INT64")]
    t = bigquery.Table(TABLE, schema=schema)
    t.time_partitioning = bigquery.TimePartitioning(field="date")
    client.create_table(t, exists_ok=True)
    table = table[COLUMNS].copy()
    table["shares_outstanding"] = table["shares_outstanding"].astype("Int64")
    client.load_table_from_dataframe(table, f"{TABLE}${day:%Y%m%d}", job_config=bigquery.LoadJobConfig(
        write_disposition="WRITE_TRUNCATE", schema=schema)).result()


def gather(client, day, batch):
    tickers = sorted(E.listed(E.profile(client))["ticker"])
    new = collect(tickers, day, batch)
    return new, tickers, refusal(len(new), len(tickers), day)


def refresh(client, day, batch=quote_batch):
    """Nightly update for one trading day. Returns (report lines, problem or None). Never raises."""
    try:
        day = pd.Timestamp(day).date()
        new, tickers, why = gather(client, day, batch)
        if why:
            return [f"Not saved: {why}."], f"Market caps not saved: {why}"
        save(client, new, day)
        return [f"Saved {len(new):,} of {len(tickers):,} listed stocks for {day} to market_cap_daily."], None
    except Exception as ex:
        msg = f"{type(ex).__name__}: {str(ex)[:200]}"
        return [f"Not saved: {msg}."], f"Market caps not saved: {msg}"


def _read(client, sql):
    """Query result, or None if the table can't be read (not created yet, or any other problem)."""
    try:
        return client.query(sql).to_dataframe()
    except Exception as ex:
        print(f"market_cap_daily could not be read: {type(ex).__name__}: {str(ex)[:200]}")
        return None


def latest(client, day):
    """{ticker: (market cap, 'YYYY-MM-DD' it is from)}: each stock's last figure up to that day."""
    day = pd.Timestamp(day)
    t = _read(client, f"""SELECT ticker, date, market_cap FROM `{TABLE}`
        WHERE date BETWEEN DATE '{day - pd.Timedelta(days=LOOKBACK_DAYS):%Y-%m-%d}' AND DATE '{day:%Y-%m-%d}'
        QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY date DESC) = 1""")
    return {} if t is None else {r.ticker: (int(r.market_cap), str(r.date)[:10]) for r in t.itertuples()}


def for_watchlist(client, since):
    """{(day, ticker): market cap} for the stocks on each past day's watchlist."""
    t = _read(client, f"""SELECT m.date, m.ticker, m.market_cap FROM `{TABLE}` m
        JOIN (SELECT DISTINCT date, ticker FROM `{HISTORY_TABLE}` WHERE date >= DATE '{since:%Y-%m-%d}') w
          ON m.date = w.date AND m.ticker = w.ticker
        WHERE m.date >= DATE '{since:%Y-%m-%d}'""")
    return {} if t is None else {(str(r.date)[:10], r.ticker): int(r.market_cap) for r in t.itertuples()}


def main(argv=(), batch=quote_batch):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    write = list(argv) == ["write"]
    day = pd.Timestamp(client.query(f"""SELECT MAX(date) AS d FROM `{C.PRICE_TABLE}`
        WHERE ticker = '{C.REFERENCE_TICKER}' AND date >= DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)""")
                       .to_dataframe()["d"].iloc[0]).date()
    new, tickers, why = gather(client, day, batch)
    cap = new["market_cap"] / 1e9
    rep.section("Market cap" + ("" if write else " (trial, nothing written)"), [
        f"{len(new):,} of {len(tickers):,} listed stocks have a figure for {day}; "
        f"{int(new['shares_outstanding'].notna().sum()):,} also have shares outstanding."])
    rep.table("By size", pd.cut(cap, [0, 0.3, 2, 10, 200, 1e9], right=False,
                                labels=["under $0.3B", "$0.3-2B", "$2-10B", "$10-200B", "$200B+"])
              .value_counts(sort=False).rename_axis("market cap").reset_index(name="stocks"))
    show = new.assign(billions=cap.round(2))[["ticker", "billions", "price", "shares_outstanding"]].sort_values("billions")
    rep.table("Largest", show.iloc[::-1].head(10))
    rep.table("Smallest", show.head(10))
    ratio = new["market_cap"] / (pd.to_numeric(new["price"]) * pd.to_numeric(new["shares_outstanding"]))
    rep.table("Market cap is not price × shares (more than 10% apart): several share classes, or a wrong share count",
              show.assign(ratio=ratio.round(2))[(ratio - 1).abs() > 0.10], max_rows=60)
    miss = sorted(set(tickers) - set(new["ticker"]))
    rep.section(f"No figure ({len(miss)})", [", ".join(miss[:300])])
    ok = True
    if why:
        rep.error(f"Not saved: {why}.") if write else rep.warning(f"Would not be saved: {why}.")
        ok = not write
    elif write:
        save(client, new, day)
        n = client.query(f"""SELECT COUNT(*) AS n, COUNT(DISTINCT ticker) AS t, SUM(market_cap) AS s
                             FROM `{TABLE}` WHERE date = DATE '{day}'""").to_dataframe().iloc[0]
        ok = int(n["n"]) == int(n["t"]) == len(new) and int(n["s"]) == int(new["market_cap"].sum())
        rep.section("Written", [f"{'ok' if ok else 'FAILED'}: {TABLE} has {int(n['n']):,} rows for {day}, "
                                f"{int(n['t']):,} different stocks; {len(new):,} were sent."])
    rep.write()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
