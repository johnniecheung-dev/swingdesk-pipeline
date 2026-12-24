"""Next report date of every listed stock, from Yahoo, for the table upcoming_earnings.

  python -m pipeline.earnings_upcoming          trial: fetch, check and report; nothing is written
  python -m pipeline.earnings_upcoming write    also replaces upcoming_earnings with the result
The nightly run calls refresh(), and the watchlist reads the table through stored_dates().

Kept apart from historical_earnings because these dates move and are often Yahoo's estimate.
One row per stock: ticker, earnings_date (New York day), latest_date (end of Yahoo's range, normally the same day),
is_estimate (True = not confirmed; empty = Yahoo doesn't say), session (before open / after close / during the day),
checked_at (when Yahoo last gave this date).
Dates come in batches from Yahoo's quote service; stocks without one there are asked for one by one. A sample
is compared with Yahoo's earnings calendar page. If Yahoo gives nothing for a stock this time, its last known
date is kept while it still lies ahead. Nothing is written when too few stocks have a date.
"""
import base64
import gzip
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from . import config as C
from . import earnings_backfill as B
from . import earnings_coverage as E
from .report import Report

TABLE = f"{C.PROJECT}.{C.DATASET}.upcoming_earnings"
NY = "America/New_York"
BATCH, SAMPLE = 100, 40
MAX_SINGLE = 300                             # more than this without a date = Yahoo trouble: no one-by-one lookups
MIN_SHARE, MIN_VS_STORED = 0.70, 0.80        # of listed stocks / of the dates already stored
COLUMNS = ["ticker", "earnings_date", "latest_date", "is_estimate", "session", "checked_at"]


def quote_batch(tickers):
    """Yahoo's quote records for up to BATCH tickers."""
    from yfinance.data import YfData
    for attempt in range(4):
        try:
            j = YfData().get_raw_json("https://query1.finance.yahoo.com/v7/finance/quote",
                                      params={"symbols": ",".join(tickers), "formatted": "false"})
            return j["quoteResponse"]["result"]
        except Exception as ex:
            print(f"   quote batch {tickers[0]}…: {type(ex).__name__} {str(ex)[:80]} (try {attempt + 1})")
            time.sleep(4 * 2 ** attempt + random.uniform(0, 2))
    return []


def calendar_one(ticker):
    """(first date, last date, estimate?) from the stock's own calendar, or None."""
    import yfinance as yf
    time.sleep(random.uniform(0.2, 0.6))
    try:
        c = yf.Ticker(ticker).calendar or {}
        d = sorted(c.get("Earnings Date") or [])
        return (d[0], d[-1], c.get("Is Earnings Date Estimate")) if d else None
    except Exception:
        return None


def from_quote(q, today):
    """One row from a quote record, or None if it has no date from today on."""
    ts = lambda k: pd.Timestamp(q[k], unit="s", tz="UTC").tz_convert(NY) if q.get(k) else None       # noqa: E731
    first, last = ts("earningsTimestampStart"), ts("earningsTimestampEnd")
    if first is None or first.date() < today:
        first = last = ts("earningsTimestamp")
        if first is None or first.date() < today:
            return None
    last = last if last is not None and last >= first else first
    m = first.hour * 60 + first.minute
    return {"ticker": q["symbol"], "earnings_date": first.date(), "latest_date": last.date(),
            "is_estimate": q.get("isEarningsDateEstimate"),
            "session": "before open" if 0 < m < 570 else "after close" if m >= 960 else "during the day" if m else None}


def collect(tickers, today, batch=quote_batch, one=calendar_one):
    """(rows, how many came from the per-stock lookup)"""
    parts = [tickers[k:k + BATCH] for k in range(0, len(tickers), BATCH)]
    rows, want, silent = {}, set(tickers), 0
    for p in parts:
        answer = batch(p)
        silent = 0 if answer else silent + 1
        if silent == 2:                      # each batch was already tried four times
            raise RuntimeError("Yahoo's quote service did not answer")
        for q in answer:
            r = from_quote(q, today)
            if r and r["ticker"] in want:
                rows[r["ticker"]] = r
        time.sleep(0 if batch is not quote_batch else 0.7)
    rest = [t for t in tickers if t not in rows]
    if len(rest) > MAX_SINGLE:
        rest = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        found = list(ex.map(one, rest))
    extra = 0
    for t, x in zip(rest, found):
        if x and x[0] >= today:
            rows[t] = {"ticker": t, "earnings_date": x[0], "latest_date": x[1], "is_estimate": x[2], "session": None}
            extra += 1
    return pd.DataFrame(rows.values(), columns=COLUMNS[:-1]), extra


def merge_old(new, old, today):
    """Adds stored dates still ahead for stocks Yahoo gave nothing for this time."""
    if old is None or old.empty:
        return new, 0
    keep = old[~old["ticker"].isin(new["ticker"]) & (pd.to_datetime(old["earnings_date"]) >= pd.Timestamp(today))]
    return (pd.concat([new, keep[COLUMNS]], ignore_index=True) if len(keep) else new), len(keep)


def refusal(found, listed, stored):
    """Why the result must not be written, or None."""
    if found < MIN_SHARE * listed:
        return f"only {found:,} of {listed:,} listed stocks have a date (minimum {MIN_SHARE:.0%})"
    if found < MIN_VS_STORED * stored:
        return f"only {found:,} dates, while {stored:,} are stored (minimum {MIN_VS_STORED:.0%} of those)"
    return None


def read(client):
    """The stored table, or None if it doesn't exist."""
    from google.api_core.exceptions import NotFound
    try:
        client.get_table(TABLE)
    except NotFound:
        return None
    return client.query(f"SELECT {', '.join(COLUMNS)} FROM `{TABLE}`").to_dataframe()


def save(client, table):
    from google.cloud import bigquery
    table = table[COLUMNS].copy()
    table["is_estimate"] = table["is_estimate"].astype("boolean")
    f = bigquery.SchemaField
    client.load_table_from_dataframe(table, TABLE, job_config=bigquery.LoadJobConfig(
        write_disposition="WRITE_TRUNCATE", schema=[
            f("ticker", "STRING", "REQUIRED"), f("earnings_date", "DATE", "REQUIRED"), f("latest_date", "DATE"),
            f("is_estimate", "BOOL"), f("session", "STRING"), f("checked_at", "TIMESTAMP")])).result()


def gather(client, prof_all, batch, one):
    """Everything short of writing: (new rows, rows to store, kept, from one-by-one, tickers, today, reason not to write)"""
    now = pd.Timestamp.now(tz="UTC").floor("s")
    today = now.tz_convert(NY).date()
    tickers = sorted(t for t in E.listed(prof_all)["ticker"] if t not in B.NO_REPORTS)
    old = read(client)
    new, extra = collect(tickers, today, batch, one)
    new["checked_at"] = now
    ahead = 0 if old is None else int((pd.to_datetime(old["earnings_date"]) >= pd.Timestamp(today)).sum())
    table, kept = merge_old(new, old, today)
    return new, table, kept, extra, tickers, today, refusal(len(new), len(tickers), ahead)


def refresh(client, batch=quote_batch, one=calendar_one):
    """Nightly update. Returns (report lines, problem or None). Never raises: earnings must not stop the website."""
    try:
        new, table, kept, _, tickers, _, why = gather(client, E.profile(client), batch, one)
        if why:
            return [f"Not updated: {why}."], f"Upcoming earnings not updated: {why}"
        save(client, table)
        sure = int((new["is_estimate"] == False).sum())                    # noqa: E712
        return [f"{len(new):,} of {len(tickers):,} listed stocks have an upcoming date ({sure:,} confirmed); "
                f"{kept:,} earlier dates kept."], None
    except Exception as ex:
        msg = f"{type(ex).__name__}: {str(ex)[:200]}"
        return [f"Not updated: {msg}."], f"Upcoming earnings not updated: {msg}"


def stored_dates(client, today):
    """{ticker: 'YYYY-MM-DD'} for the dates still ahead; empty if the table can't be read."""
    try:
        t = read(client)
    except Exception as ex:
        print(f"upcoming_earnings could not be read: {type(ex).__name__}: {str(ex)[:200]}")
        t = None
    if t is None or t.empty:
        return {}
    d = pd.to_datetime(t["earnings_date"])
    ok = d >= pd.Timestamp(today)
    return dict(zip(t["ticker"][ok], d[ok].dt.strftime("%Y-%m-%d")))


def main(argv, batch=quote_batch, one=calendar_one, page=B.fetch_one):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    write = bool(argv) and argv[0] == "write"
    prof_all, _, bars = E.load(client, pd.Timestamp.now(tz=NY).date())
    new, table, kept, extra, tickers, today, why = gather(client, prof_all, batch, one)

    pick = sorted(set(B.CONTROL) | set(random.Random(7).sample(tickers, min(SAMPLE, len(tickers)))))
    got, _ = B.fetch(pick, page, 0 if page is not B.fetch_one else 20)
    rows = []
    for t, x in got.items():
        d = sorted(v.date() for v in x["ts"] if v.date() >= today)
        n = new[new["ticker"] == t]
        if d and len(n):
            rows.append({"ticker": t, "table": n["earnings_date"].iloc[0], "calendar page": d[0],
                         "days apart": abs((n["earnings_date"].iloc[0] - d[0]).days)})
    cmp = pd.DataFrame(rows, columns=["ticker", "table", "calendar page", "days apart"])

    days = (pd.to_datetime(new["earnings_date"]) - pd.Timestamp(today)).dt.days
    dollars = bars.set_index("ticker")["dollars"]
    miss = sorted((t for t in tickers if t not in set(new["ticker"])), key=lambda t: -(dollars.get(t) or 0) if pd.notna(dollars.get(t)) else 0)
    rep.section("Upcoming earnings" + ("" if write else " (trial, nothing written)"), [
        f"{len(new):,} of {len(tickers):,} listed stocks have an upcoming date ({extra:,} from the one-by-one lookup); "
        f"{kept:,} earlier dates kept.",
        f"Estimates: {int((new['is_estimate'] == True).sum()):,}; confirmed: {int((new['is_estimate'] == False).sum()):,}; "  # noqa: E712
        f"not stated: {int(new['is_estimate'].isna().sum()):,}. A range of days: {int((new['latest_date'] > new['earnings_date']).sum()):,}.",
        f"Compared with Yahoo's calendar page: {int((cmp['days apart'] == 0).sum())} of {len(cmp)} the same day, "
        f"{int((cmp['days apart'] == 1).sum())} one day apart, {int((cmp['days apart'] > 1).sum())} further apart."])
    rep.table("When they report", pd.cut(days, [-1, 7, 14, 30, 60, 100, 9999],
                                         labels=["next 7 days", "8–14", "15–30", "31–60", "61–100", "later"])
              .value_counts(sort=False).rename_axis("days ahead").reset_index(name="stocks"))
    rep.table("Session", new["session"].fillna("not stated").value_counts().rename_axis("session").reset_index(name="stocks"))
    rep.table("Not the same day as the calendar page", cmp[cmp["days apart"] > 0])
    rep.table("Next 14 days", new[days <= 14].sort_values(["earnings_date", "ticker"])[COLUMNS[:-1]], max_rows=60)
    rep.section(f"No date found ({len(miss)}), most traded first", [", ".join(miss)])

    if why:
        rep.error(f"Not written: {why}.") if write else rep.warning(f"Would not be written: {why}.")
    elif write:
        save(client, table)
        n = client.query(f"SELECT COUNT(*) AS n, COUNT(DISTINCT ticker) AS t, MIN(earnings_date) AS a, MAX(earnings_date) AS b "
                         f"FROM `{TABLE}`").to_dataframe().iloc[0]
        ok = int(n["n"]) == int(n["t"]) == len(table)
        rep.section("Written", [f"{'ok' if ok else 'FAILED'}: {TABLE} now has {int(n['n']):,} rows, one per stock, "
                                f"{n['a']} to {n['b']}."])
        why = None if ok else "row count"
    rep.write()
    b = base64.b64encode(gzip.compress(new[COLUMNS[:-1]].to_csv(index=False).encode())).decode()    # the full list, for the log
    for k in range(0, len(b), 4000):
        print("EUP " + b[k:k + 4000])
    return 1 if write and why else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
