"""Read-only: the daily breadth regime (as on the dashboard) from FROM to today.

  python -m pipeline.regime_history [FROM]        FROM = YYYY-MM-DD, default 2015-01-01

Prints one CSV line per day to the log, between the markers REGIME_CSV_BEGIN / REGIME_CSV_END
(date, raw regime, confirmed regime, ratio_65d, pct_net_highs_ma, pct_ma50, n_stocks), and a
summary by year on the Summary page. Uses the dashboard's own query and rules
(breadth.q1_sql, _classify_regime, _confirm_regime). Nothing is written anywhere.
"""
import sys

import pandas as pd
from google.cloud import bigquery

from . import breadth as BR
from . import config as C
from .report import Report


def main(argv):
    first = pd.Timestamp(argv[0]) if argv and argv[0].strip() else pd.Timestamp("2015-01-01")
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()

    saved = C.DISPLAY_DAYS, C.Q1_LOOKBACK_DAYS
    C.DISPLAY_DAYS = (today - first).days + 10
    C.Q1_LOOKBACK_DAYS = C.DISPLAY_DAYS + C.WARMUP_DAYS + 400
    try:
        raw = client.query(BR.q1_sql(f"{today:%Y-%m-%d}")).to_dataframe()
    finally:
        C.DISPLAY_DAYS, C.Q1_LOOKBACK_DAYS = saved
    raw, dropped = BR.drop_partial_last_day(raw)
    b = BR.daily_breadth(raw)
    del raw
    b["raw"] = BR._classify_regime(b).values
    b["regime"] = BR._confirm_regime(b["raw"], C.REGIME_CONFIRM_DAYS).values
    b = b[b["date"] >= first].reset_index(drop=True)

    print("REGIME_CSV_BEGIN")
    print("date,raw,regime,ratio_65d,pct_net_highs_ma,pct_ma50,n_stocks")
    for r in b.itertuples():
        print(f"{r.date:%Y-%m-%d},{r.raw},{r.regime},{r.ratio_65d:.3f},{r.pct_net_highs_ma:.3f},"
              f"{r.pct_ma50:.2f},{r.n_stocks}")
    print("REGIME_CSV_END")

    by_year = (b.assign(year=b["date"].dt.year).groupby(["year", "regime"]).size()
                .unstack(fill_value=0).reset_index())
    rep.section("Regime history", [f"{len(b):,} days, {b['date'].min():%Y-%m-%d} → {b['date'].max():%Y-%m-%d}",
                                   f"Partial last day dropped: {dropped or 'none'}",
                                   "Full daily list: in the log, between REGIME_CSV_BEGIN and REGIME_CSV_END."])
    rep.table("Days per regime, by year", by_year)
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
