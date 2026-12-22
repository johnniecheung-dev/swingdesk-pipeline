"""Step 2: load the downloaded bars into BigQuery.

Based on your PHASE 2 upload script (staging table + deduplicated MERGE, then
days_of_history, RS and RS 3M). Changes:
  - takes the DataFrame from the download step (no CSV folder scan)
  - fix #3: every statement is limited by date so BigQuery reads only the
    months it needs from the partitioned table
  - fix #6: days_of_history is recalculated for every ticker in staging and
    only rows whose value changed are written
  - the RS look-back starts from the earliest staged date, not from today
The RS formulas, eligibility rules and the MERGE logic are unchanged.
"""
from google.cloud import bigquery

from . import config as C


def _q(client, sql):
    job = client.query(sql)
    job.result()
    return job


def run(client, prices):
    """prices: ticker, date (datetime.date), open, high, low, close, volume."""
    df = prices[["ticker", "date", "open", "high", "low", "close", "volume"]].copy()
    df["rs_rating"] = None
    df["rs_rating"] = df["rs_rating"].astype(float)
    min_date = min(df["date"])
    max_date = max(df["date"])
    d0 = f"DATE '{min_date:%Y-%m-%d}'"
    d1 = f"DATE '{max_date:%Y-%m-%d}'"

    schema = [bigquery.SchemaField("ticker", "STRING"),
              bigquery.SchemaField("date", "DATE"),
              bigquery.SchemaField("open", "FLOAT64"),
              bigquery.SchemaField("high", "FLOAT64"),
              bigquery.SchemaField("low", "FLOAT64"),
              bigquery.SchemaField("close", "FLOAT64"),
              bigquery.SchemaField("volume", "INT64"),
              bigquery.SchemaField("rs_rating", "FLOAT64")]
    load = client.load_table_from_dataframe(
        df, C.STAGING_TABLE,
        job_config=bigquery.LoadJobConfig(schema=schema, write_disposition="WRITE_TRUNCATE"))
    load.result()
    print(f"Staging upload complete ({load.output_rows:,} rows, {min_date} → {max_date})")

    T, S = C.PRICE_TABLE, C.STAGING_TABLE

    # Re-downloaded rows overwrite prices and blank both RS columns, so every
    # stock is re-ranked together for those dates (fix #7).
    merge_sql = f"""
    MERGE `{T}` T
    USING `{S}` S
      ON T.ticker = S.ticker
     AND T.date   = S.date
     AND T.date  >= {d0}
    WHEN MATCHED THEN UPDATE SET
      T.open = S.open, T.high = S.high, T.low = S.low, T.close = S.close, T.volume = S.volume,
      T.rs_rating = NULL, T.rs_rating_3m = NULL
    WHEN NOT MATCHED THEN
      INSERT (ticker, date, open, high, low, close, volume, rs_rating, rs_rating_3m)
      VALUES (S.ticker, S.date, S.open, S.high, S.low, S.close, S.volume, NULL, NULL)
    """

    # Fix #6: full history is needed per ticker for a correct running count, so
    # this reads all dates for the staged tickers; it writes only rows that changed.
    doh_sql = f"""
    UPDATE `{T}` target
    SET days_of_history = source.doh
    FROM (
      SELECT ticker, date,
             COUNT(*) OVER (PARTITION BY ticker ORDER BY date
                            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS doh
      FROM `{T}`
      WHERE ticker IN (SELECT DISTINCT ticker FROM `{S}`)
    ) source
    WHERE target.ticker = source.ticker
      AND target.date   = source.date
      AND target.ticker IN (SELECT DISTINCT ticker FROM `{S}`)
      AND (target.days_of_history IS NULL OR target.days_of_history != source.doh)
    """

    rs_sql = f"""
    UPDATE `{T}` target
    SET rs_rating = source.new_rs
    FROM (
      WITH NewKeys AS (SELECT DISTINCT ticker, date FROM `{S}`),
      FullHistory AS (
        SELECT ticker, date, close FROM `{T}`
        WHERE date BETWEEN DATE_SUB({d0}, INTERVAL 15 MONTH) AND {d1}
          AND close > 0
      ),
      FullWindow AS (
        SELECT ticker, date,
          (close / LAG(close, 63)  OVER (PARTITION BY ticker ORDER BY date)) - 1 AS q1_perf,
          (close / LAG(close, 126) OVER (PARTITION BY ticker ORDER BY date)) - 1 AS q2_perf,
          (close / LAG(close, 189) OVER (PARTITION BY ticker ORDER BY date)) - 1 AS q3_perf,
          (close / LAG(close, 252) OVER (PARTITION BY ticker ORDER BY date)) - 1 AS q4_perf
        FROM FullHistory
      ),
      AllScores AS (
        SELECT fw.ticker, fw.date,
          fw.q1_perf * 0.4 + fw.q2_perf * 0.2 + fw.q3_perf * 0.2 + fw.q4_perf * 0.2 AS raw_score
        FROM FullWindow fw
        JOIN `{T}` m ON fw.ticker = m.ticker AND fw.date = m.date
        WHERE m.date >= {d0}
          AND fw.date IN (SELECT DISTINCT date FROM NewKeys)
          AND m.days_of_history > 252
          AND fw.q1_perf IS NOT NULL AND fw.q2_perf IS NOT NULL
          AND fw.q3_perf IS NOT NULL AND fw.q4_perf IS NOT NULL
      ),
      Ranked AS (
        SELECT ticker, date,
          ROUND(PERCENT_RANK() OVER (PARTITION BY date ORDER BY raw_score) * 99, 0) AS new_rs
        FROM AllScores
      )
      SELECT r.ticker, r.date, r.new_rs
      FROM Ranked r JOIN NewKeys nk ON r.ticker = nk.ticker AND r.date = nk.date
    ) source
    WHERE target.ticker = source.ticker
      AND target.date   = source.date
      AND target.date  >= {d0}
      AND target.rs_rating IS NULL
    """

    rs3m_sql = f"""
    UPDATE `{T}` target
    SET rs_rating_3m = source.new_rs_3m
    FROM (
      WITH NewKeys AS (SELECT DISTINCT ticker, date FROM `{S}`),
      FullHistory3M AS (
        SELECT ticker, date, close FROM `{T}`
        WHERE date BETWEEN DATE_SUB({d0}, INTERVAL 6 MONTH) AND {d1}
          AND close > 0
      ),
      FullWindow3M AS (
        SELECT ticker, date,
          (close / LAG(close, 63) OVER (PARTITION BY ticker ORDER BY date)) - 1 AS q1_perf
        FROM FullHistory3M
      ),
      AllScores3M AS (
        SELECT fw.ticker, fw.date, fw.q1_perf AS raw_score
        FROM FullWindow3M fw
        JOIN `{T}` m ON fw.ticker = m.ticker AND fw.date = m.date
        WHERE m.date >= {d0}
          AND fw.date IN (SELECT DISTINCT date FROM NewKeys)
          AND m.days_of_history > 63
          AND fw.q1_perf IS NOT NULL
      ),
      Ranked3M AS (
        SELECT ticker, date,
          ROUND(PERCENT_RANK() OVER (PARTITION BY date ORDER BY raw_score) * 99, 0) AS new_rs_3m
        FROM AllScores3M
      )
      SELECT r.ticker, r.date, r.new_rs_3m
      FROM Ranked3M r JOIN NewKeys nk ON r.ticker = nk.ticker AND r.date = nk.date
    ) source
    WHERE target.ticker = source.ticker
      AND target.date   = source.date
      AND target.date  >= {d0}
      AND target.rs_rating_3m IS NULL
    """

    stats = {"rows_staged": len(df)}
    for name, sql in [("merge", merge_sql), ("days_of_history", doh_sql),
                      ("rs_rating", rs_sql), ("rs_rating_3m", rs3m_sql)]:
        print(f"Running {name}…")
        job = _q(client, sql)
        stats[name] = {"rows": job.num_dml_affected_rows,
                       "gb": round((job.total_bytes_processed or 0) / 1e9, 3)}
        print(f"   {job.num_dml_affected_rows:,} rows, {stats[name]['gb']} GB processed")
    return stats
