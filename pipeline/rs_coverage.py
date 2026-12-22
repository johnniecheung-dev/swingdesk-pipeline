"""Read-only: how much of stock_daily_metrics has an RS rating, year by year.

  python -m pipeline.rs_coverage

Nothing is written. Rows with 252 or fewer days of history get no RS by design
(a stock needs a year of prices), so `missing (eligible)` counts only rows that should have one.
"""
import sys

import pandas as pd

from . import config as C
from .report import Report

SQL = f"""
SELECT
  EXTRACT(YEAR FROM date)                                   AS year,
  COUNT(DISTINCT date)                                      AS days,
  COUNT(DISTINCT ticker)                                    AS tickers,
  COUNT(*)                                                  AS rows_,
  COUNTIF(rs_rating IS NOT NULL)                            AS with_rs,
  COUNTIF(rs_rating_3m IS NOT NULL)                         AS with_rs_3m,
  COUNTIF(days_of_history > 252 AND rs_rating IS NULL)      AS missing_eligible,
  COUNTIF(days_of_history IS NULL)                          AS no_days_of_history,
  COUNTIF(rs_rating >= {C.RS_THRESHOLD})                    AS rs_ge_threshold,
  MIN(rs_rating)                                            AS rs_min,
  MAX(rs_rating)                                            AS rs_max
FROM `{C.PRICE_TABLE}`
WHERE date >= DATE '2000-01-01'
GROUP BY year
ORDER BY year
"""


def main(argv):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    job = client.query(SQL)
    df = job.to_dataframe()
    df["% with RS"] = (df["with_rs"] / df["rows_"] * 100).round(1)
    df["RS≥threshold per day"] = (df["rs_ge_threshold"] / df["days"]).round(0)
    df = df.rename(columns={"rows_": "rows"})
    rep = Report()
    rep.section("RS coverage in stock_daily_metrics", [
        f"Bytes processed: {job.total_bytes_processed or 0:,}.",
        "missing_eligible = rows with more than 252 days of history but no RS (should be 0).",
        f"RS≥threshold per day = average number of stocks per day with RS ≥ {C.RS_THRESHOLD}."])
    rep.table("By year", df[["year", "days", "tickers", "rows", "with_rs", "% with RS", "with_rs_3m",
                             "missing_eligible", "no_days_of_history", "RS≥threshold per day",
                             "rs_min", "rs_max"]].astype(str))
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
