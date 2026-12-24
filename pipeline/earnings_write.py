"""One-off WRITE to historical_earnings, approved by the owner on 2026-12-24.

  python -m pipeline.earnings_write

1. Copies the table to historical_earnings_backup_20261224 (never overwrites an existing backup).
2. In one transaction: removes repeated rows, then adds the reviewed dates in data/earnings_backfill_20261224.csv.
   Repeated = same stock and day. One row is kept if the figures are identical, or if exactly one of the rows has
   a reported EPS (that one is kept). Anything else is left alone and listed.
   A date is added only if the table has none for that stock within 10 days, so a second run adds nothing.
3. The row count is checked inside the transaction (a mismatch undoes everything), the contents after it.
"""
import json
import sys
from pathlib import Path

import pandas as pd

from . import config as C
from . import earnings_coverage as E
from .earnings_backfill import COLS, NEAR, compare
from .report import Report

TABLE = E.EARNINGS_TABLE
BACKUP = f"{TABLE}_backup_20261224"
ROWS = Path(__file__).resolve().parent.parent / "data" / "earnings_backfill_20261224.csv"

KEEP_SQL = f"""
CREATE TEMP TABLE fixed AS
WITH g AS (
  SELECT ticker, DATE(earnings_date) AS day
  FROM `{TABLE}`
  WHERE ticker IS NOT NULL AND earnings_date IS NOT NULL
  GROUP BY ticker, day
  HAVING COUNT(*) > 1
     AND (COUNTIF(reported_eps IS NOT NULL AND NOT IS_NAN(reported_eps)) = 1
          OR COUNT(DISTINCT TO_JSON_STRING(STRUCT(eps_estimate, reported_eps, surprise_pct))) = 1)
)
SELECT t.*
FROM `{TABLE}` t JOIN g ON t.ticker = g.ticker AND DATE(t.earnings_date) = g.day
WHERE TRUE
QUALIFY ROW_NUMBER() OVER (PARTITION BY t.ticker, DATE(t.earnings_date)
                           ORDER BY IF(t.reported_eps IS NULL OR IS_NAN(t.reported_eps), 1, 0), t.earnings_date DESC) = 1"""
DELETE_SQL = f"""
DELETE FROM `{TABLE}` t
WHERE EXISTS (SELECT 1 FROM fixed f
              WHERE f.ticker = t.ticker AND DATE(f.earnings_date) = DATE(t.earnings_date))"""
PUT_BACK_SQL = f"""
INSERT INTO `{TABLE}` (ticker, earnings_date, eps_estimate, reported_eps, surprise_pct)
SELECT ticker, earnings_date, eps_estimate, reported_eps, surprise_pct FROM fixed"""
ADD_SQL = f"""
INSERT INTO `{TABLE}` (ticker, earnings_date, eps_estimate, reported_eps, surprise_pct)
WITH n AS (
  SELECT JSON_VALUE(x, '$.ticker') AS ticker, TIMESTAMP(JSON_VALUE(x, '$.ts')) AS ts,
         CAST(JSON_VALUE(x, '$.eps_estimate') AS FLOAT64) AS eps_estimate,
         CAST(JSON_VALUE(x, '$.reported_eps') AS FLOAT64) AS reported_eps,
         CAST(JSON_VALUE(x, '$.surprise_pct') AS FLOAT64) AS surprise_pct
  FROM UNNEST(JSON_QUERY_ARRAY(@rows)) AS x
)
SELECT ticker, ts, eps_estimate, reported_eps, surprise_pct FROM n
WHERE NOT EXISTS (SELECT 1 FROM `{TABLE}` t
                  WHERE t.ticker = n.ticker
                    AND ABS(DATE_DIFF(DATE(t.earnings_date), DATE(n.ts, 'America/New_York'), DAY)) <= {NEAR})"""
CHECK_SQL = f"ASSERT (SELECT COUNT(*) FROM `{TABLE}`) = @expected AS 'Unexpected row count: nothing was changed'"
SCRIPT = ";\n".join(["BEGIN TRANSACTION", KEEP_SQL, DELETE_SQL, PUT_BACK_SQL, ADD_SQL, CHECK_SQL,
                     "COMMIT TRANSACTION"]) + ";"


def plan(earn, new, today):
    """(rows to remove, stock-days left alone, rows to add), worked out here to check the SQL against."""
    x = earn[earn.duplicated(["ticker", "ed"], keep=False) & earn["ticker"].notna() & earn["ed"].notna()]
    remove, alone = 0, []
    for key, g in x.groupby(["ticker", "ed"]):
        if g["reported_eps"].notna().sum() == 1 or len(g[COLS].drop_duplicates()) == 1:
            remove += len(g) - 1
        else:
            alone.append(key)
    y = compare(new, earn[["ticker", "ed"]], today)
    return remove, alone, y[y["new"]]


def read_rows():
    new = pd.read_csv(ROWS)
    new["ts"] = pd.to_datetime(new["ts"], utc=True).dt.tz_convert("America/New_York")
    return new


def main(argv):
    from google.api_core.exceptions import NotFound
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    count = lambda t: int(client.query(f"SELECT COUNT(*) AS n FROM `{t}`").to_dataframe()["n"].iloc[0])   # noqa: E731
    before_n = count(TABLE)
    _, before, _ = E.load(client, today)
    new = read_rows()
    remove, alone, add = plan(before, new, today)
    expected = before_n - remove + len(add)

    try:
        client.get_table(BACKUP)
        exists = True
    except NotFound:
        exists = False
    if not exists:
        client.query(f"CREATE TABLE `{BACKUP}` COPY `{TABLE}`").result()
    if count(BACKUP) != before_n:
        rep.error(f"The backup has {count(BACKUP):,} rows and the table {before_n:,}. Stopped; nothing was changed.")
        return 1
    print(f"Backup ready: {BACKUP}, {before_n:,} rows. Removing {remove:,}, adding {len(add):,}, expecting {expected:,}.")

    payload = json.dumps([{"ticker": r.ticker, "ts": r.ts.isoformat(),
                           **{c: None if pd.isna(getattr(r, c)) else float(getattr(r, c)) for c in COLS}}
                          for r in new.itertuples()])
    client.query(SCRIPT, job_config=bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("rows", "STRING", payload),
        bigquery.ScalarQueryParameter("expected", "INT64", expected)])).result()

    _, after, _ = E.load(client, today)
    keys = lambda d, c=("ticker", "ed"): set(d[list(c)].dropna().itertuples(index=False, name=None))      # noqa: E731
    full = ("ticker", "ed", "reported_eps")
    checks = {"row count": count(TABLE) == expected,
              "no stock-day lost": keys(before) <= keys(after),
              "no reported EPS lost": keys(before, full) <= keys(after, full),
              "every approved date is in": keys(add.assign(ed=add["ts"].dt.tz_convert("UTC").dt.tz_localize(None)
                                                          .dt.normalize())) <= keys(after),
              "only the listed repeats remain": keys(after[after.duplicated(["ticker", "ed"])]) <= set(alone)}
    rep.section("historical_earnings updated", [
        f"Rows: {before_n:,} before, {remove:,} repeated rows removed, {len(add):,} dates added, {count(TABLE):,} now.",
        f"Backup: {BACKUP} ({count(BACKUP):,} rows).",
        *[f"{'ok' if ok else 'FAILED'}: {k}" for k, ok in checks.items()]])
    left = before.merge(pd.DataFrame(alone, columns=["ticker", "ed"]), on=["ticker", "ed"])
    rep.table(f"Repeated days left alone ({len(alone)})", left.sort_values(["ticker", "ts"]).astype(str), max_rows=60)
    rep.write()
    if not all(checks.values()):
        rep.error("A check failed after the write. The backup holds the original table.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
