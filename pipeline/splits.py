"""Split report (flag only). Nothing in BigQuery is changed except the split_flags log.

Three checks, each a reason to look at a ticker before trusting its RS:
  yahoo_event : Yahoo lists a split inside the download window
  restated    : a re-downloaded close differs from the stored close for the same
                day by more than SPLIT_RESTATE_TOL. Yahoo re-adjusts history after a
                split, so this catches splits even when no event is returned.
  jump        : close / previous close is at or beyond SPLIT_JUMP_UP / SPLIT_JUMP_DOWN
"""
import pandas as pd
from google.cloud import bigquery

from . import config as C

COLUMNS = ["ticker", "date", "check", "ratio", "likely_split", "detail"]


def _nearest_split(r):
    if r is None or not pd.notna(r) or r <= 0:
        return ""
    best = min(C.COMMON_SPLIT_RATIOS, key=lambda s: abs(r / s - 1))
    if abs(r / best - 1) > 0.05:
        return ""
    # a close that halves after a 2-for-1 split shows as ratio 1/2
    return f"{round(1 / best)}-for-1" if best < 1 else f"1-for-{round(best)}"


def stored_closes(client, tickers, since):
    names = ", ".join(f"'{t}'" for t in sorted(set(tickers)))
    df = client.query(f"""
        SELECT ticker, date, close FROM `{C.PRICE_TABLE}`
        WHERE date >= DATE '{since:%Y-%m-%d}' AND ticker IN ({names})
    """).to_dataframe()
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df[df["ticker"].isin(set(tickers))]


def detect(new, stored, yahoo_events, starts):
    """new/stored: ticker, date, close. starts: ticker -> first downloaded date.
    Returns a DataFrame of flags."""
    flags = []
    for ev in yahoo_events:
        t = "VIX" if ev["ticker"] == "^VIX" else ev["ticker"]
        flags.append({"ticker": t, "date": ev["date"], "check": "yahoo_event", "ratio": None,
                      "likely_split": ev["ratio"], "detail": f"Yahoo split event {ev['ratio']}"})

    m = new.merge(stored, on=["ticker", "date"], suffixes=("_new", "_old"))
    m = m[(m["close_old"] > 0) & m["close_new"].notna()]
    m["ratio"] = m["close_new"] / m["close_old"]
    bad = m[(m["ratio"] - 1).abs() > C.SPLIT_RESTATE_TOL]
    for t, g in bad.groupby("ticker"):
        r = float(g["ratio"].median())
        flags.append({"ticker": t, "date": g["date"].min(), "check": "restated", "ratio": round(r, 4),
                      "likely_split": _nearest_split(r),
                      "detail": f"{len(g)} re-downloaded day(s) differ from stored closes "
                                f"(new/stored ≈ {r:.4f}): older stored history is probably unadjusted"})

    st = stored["ticker"].map(starts)
    before = stored[st.notna() & (stored["date"] < st)].sort_values("date").groupby("ticker").tail(1)
    seq = pd.concat([before[["ticker", "date", "close"]], new[["ticker", "date", "close"]]])
    seq = seq.sort_values(["ticker", "date"]).drop_duplicates(["ticker", "date"], keep="last")
    seq["ratio"] = seq["close"] / seq.groupby("ticker")["close"].shift(1)
    jumps = seq[(seq["date"] >= seq["ticker"].map(starts)) &
                ((seq["ratio"] >= C.SPLIT_JUMP_UP) | (seq["ratio"] <= C.SPLIT_JUMP_DOWN))]
    for _, r in jumps.iterrows():
        flags.append({"ticker": r["ticker"], "date": r["date"], "check": "jump",
                      "ratio": round(float(r["ratio"]), 4), "likely_split": _nearest_split(r["ratio"]),
                      "detail": f"close moved {100 * (r['ratio'] - 1):+.1f}% from the previous stored day"})

    out = pd.DataFrame(flags, columns=COLUMNS)
    return out.sort_values(["ticker", "date", "check"]).reset_index(drop=True)


def log_to_bigquery(client, flags, run_date):
    if flags.empty:
        return
    df = flags.copy()
    df.insert(0, "run_date", run_date)
    df["ratio"] = df["ratio"].astype(float)
    schema = [bigquery.SchemaField("run_date", "DATE"),
              bigquery.SchemaField("ticker", "STRING"),
              bigquery.SchemaField("date", "DATE"),
              bigquery.SchemaField("check", "STRING"),
              bigquery.SchemaField("ratio", "FLOAT64"),
              bigquery.SchemaField("likely_split", "STRING"),
              bigquery.SchemaField("detail", "STRING")]
    job = client.load_table_from_dataframe(
        df, C.SPLIT_FLAGS_TABLE,
        job_config=bigquery.LoadJobConfig(schema=schema, write_disposition="WRITE_APPEND"))
    job.result()
