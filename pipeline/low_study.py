"""Read-only: daily market history for testing which signals show that a market low has held.

  python -m pipeline.low_study [FROM]        FROM = YYYY-MM-DD, default 2016-01-01

Prints one CSV line per day to the log, between LOW_CSV_BEGIN / LOW_CSV_END: SPY's close, the
dashboard's breadth figures (its own query and rules), and the share of stocks by position
against their moving averages, among stocks that have both averages:
  pct_both     above MA50 and above MA200
  pct_bounce   above MA50 but below MA200
Nothing is written to BigQuery or the website.
"""
import sys

import pandas as pd
from google.cloud import bigquery

from . import breadth as BR
from . import config as C
from .report import Report

COLS = ["pct_ma50", "pct_ma200", "pct_both", "pct_bounce", "net_highs_ma", "ratio_65d", "ratio_21d",
        "count_up1", "count_dn1", "momentum_pool", "n_stocks"]


def both_shares(raw):
    """Share (%) of stocks above both averages, and above MA50 only, per day."""
    d = raw[raw["ma50"].notna() & raw["ma200"].notna()]
    a50, a200 = d["close"] > d["ma50"], d["close"] > d["ma200"]
    out = (pd.DataFrame({"date": pd.to_datetime(d["date"]), "pct_both": a50 & a200, "pct_bounce": a50 & ~a200})
             .groupby("date").mean() * 100)
    return out.reset_index()


def main(argv):
    first = pd.Timestamp(argv[0]) if argv and argv[0].strip() else pd.Timestamp("2016-01-01")
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    client = bigquery.Client(project=C.PROJECT)

    saved = C.DISPLAY_DAYS, C.Q1_LOOKBACK_DAYS
    C.DISPLAY_DAYS = (today - first).days + 10
    C.Q1_LOOKBACK_DAYS = C.DISPLAY_DAYS + C.WARMUP_DAYS + 400
    try:
        raw = client.query(BR.q1_sql(f"{today:%Y-%m-%d}")).to_dataframe()
    finally:
        C.DISPLAY_DAYS, C.Q1_LOOKBACK_DAYS = saved
    raw, _ = BR.drop_partial_last_day(raw)
    b = BR.daily_breadth(raw)
    b["regime"] = BR._confirm_regime(BR._classify_regime(b), C.REGIME_CONFIRM_DAYS).values
    b = b.merge(both_shares(raw), on="date", how="left")
    del raw

    spy = client.query(f"""
        SELECT date, ANY_VALUE(close) AS spy FROM `{C.PRICE_TABLE}`
        WHERE ticker = '{C.REFERENCE_TICKER}' AND date >= DATE '{first - pd.Timedelta(days=500):%Y-%m-%d}'
        GROUP BY date ORDER BY date""").to_dataframe()
    spy["date"] = pd.to_datetime(spy["date"])
    b = spy.merge(b, on="date", how="left")     # SPY's earlier days are kept for its own averages

    print("LOW_CSV_BEGIN")
    print("date,spy," + ",".join(COLS) + ",regime")
    for r in b.itertuples():
        vals = ["" if pd.isna(getattr(r, c)) else f"{getattr(r, c):.3f}" for c in COLS]
        print(f"{r.date:%Y-%m-%d},{r.spy:.3f}," + ",".join(vals) + f",{'' if pd.isna(r.regime) else r.regime}")
    print("LOW_CSV_END")

    rep = Report()
    rep.section("Market low study", [f"{len(b):,} days, {b['date'].min():%Y-%m-%d} → {b['date'].max():%Y-%m-%d}",
                                     "Daily list: in the log, between LOW_CSV_BEGIN and LOW_CSV_END."])
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
