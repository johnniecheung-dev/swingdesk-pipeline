"""Offline check of pipeline.low_study with a fake BigQuery client."""
import contextlib
import io

import numpy as np
import pandas as pd

from pipeline import low_study as L

days = pd.bdate_range("2026-01-01", periods=30)
#            close ma50 ma200
KIND = {"BOTH": (10, 9, 8), "BOUNCE": (10, 9, 11), "DIP": (10, 11, 9), "NONE": (10, 11, 12), "NEW": (10, 9, None)}
raw = pd.DataFrame([dict(ticker=t, date=d.date(), close=float(c), rs_rating=95, ret_1d=0.0, ret_65d=30.0, ret_21d=0.0,
                         ret_13d=0.0, rs_max_cohort=95.0, ma50=float(a), ma200=np.nan if b is None else float(b),
                         high_52w=20.0, low_52w=1.0) for d in days for t, (c, a, b) in KIND.items()])
queries = []


class Job:
    def __init__(self, df): self.df = df
    def to_dataframe(self): return self.df.copy()


class Client:
    def __init__(self, project=None): pass
    def query(self, sql):
        queries.append(sql)
        return Job(pd.DataFrame({"date": [d.date() for d in days], "spy": 100.0}) if "AS spy" in sql else raw)


L.bigquery.Client = Client
out = io.StringIO()
with contextlib.redirect_stdout(out):
    assert L.main(["2026-01-01"]) == 0
text = out.getvalue()
csv = pd.read_csv(io.StringIO(text.split("LOW_CSV_BEGIN\n")[1].split("LOW_CSV_END")[0]))
last = csv.iloc[-1]
assert len(csv) == 30 and last.spy == 100
assert last.pct_both == 25 and last.pct_bounce == 25            # of the 4 stocks that have both averages
assert last.pct_ma50 == 60 and last.pct_ma200 == 50             # same as the dashboard: 3 of 5, 2 of 4
assert not any(w in q.upper() for q in queries for w in ("INSERT ", "MERGE ", "UPDATE ", "DELETE ", "CREATE "))
print("LOW STUDY CHECKS PASSED")
