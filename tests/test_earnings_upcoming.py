"""Offline checks of the upcoming-earnings table on hand-made Yahoo answers (no BigQuery, no Yahoo)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import datetime as dt
import pandas as pd
from google.api_core.exceptions import NotFound
from google.cloud import bigquery
from pipeline import earnings_upcoming as U

NOW = pd.Timestamp.now(tz=U.NY)
today = NOW.date()
at = lambda days, h, m=0: int((NOW.normalize().tz_localize(None) + pd.Timedelta(days=days, hours=h, minutes=m)).tz_localize(U.NY).timestamp())
day = lambda n: today + dt.timedelta(days=n)
q = lambda s, a, b=None, **k: {"symbol": s, "earningsTimestampStart": a, "earningsTimestampEnd": b or a, **k}

r = U.from_quote(q("A", at(20, 16, 30), isEarningsDateEstimate=False), today)
assert r["earnings_date"] == r["latest_date"] == day(20) and r["session"] == "after close" and r["is_estimate"] is False
r = U.from_quote(q("A", at(20, 7), at(24, 7), isEarningsDateEstimate=True), today)
assert (r["earnings_date"], r["latest_date"], r["session"]) == (day(20), day(24), "before open")
assert U.from_quote(q("A", at(20, 21)), today)["earnings_date"] == day(20)          # 21:00 New York is the next day in UTC
assert U.from_quote(q("A", at(-30, 16)), today) is None and U.from_quote({"symbol": "A"}, today) is None
assert U.from_quote({**q("A", at(-30, 16)), "earningsTimestamp": at(5, 8)}, today)["earnings_date"] == day(5)
assert U.from_quote(q("A", at(0, 16)), today)["earnings_date"] == today

names = [f"T{k}" for k in range(250)]
sizes = []


def batch(p):
    sizes.append(len(p))
    return [q(t, at(30, 16), isEarningsDateEstimate=True) for t in p if int(t[1:]) < limit] + [q("OTHER", at(3, 8))]


def one(t):
    return {"T248": (day(40), day(40), None), "T249": (day(-5), day(-5), None)}.get(t)


limit = 200
new, extra = U.collect(names, today, batch, one)
assert sizes == [100, 100, 50] and len(new) == 201 and extra == 1 and "OTHER" not in set(new["ticker"])
old = pd.DataFrame({"ticker": ["T0", "T230", "T231"], "earnings_date": [day(9), day(9), day(-1)], "latest_date": day(9),
                    "is_estimate": True, "session": None, "checked_at": pd.Timestamp("2026-01-01", tz="UTC")})
m, kept = U.merge_old(new.assign(checked_at=NOW), old, today)
assert kept == 1 and len(m) == 202 and m.set_index("ticker").at["T230", "earnings_date"] == day(9)
assert U.refusal(1500, 2000, 1800) is None and U.refusal(1300, 2000, 0) and U.refusal(1500, 2000, 1900)

store = {}


class Client:
    def __init__(self, **k): pass
    def get_table(self, t):
        if t not in store: raise NotFound(t)
    def load_table_from_dataframe(self, d, t, job_config):
        assert t == U.TABLE and job_config.write_disposition == "WRITE_TRUNCATE"
        import pyarrow as pa
        pa.Table.from_pandas(d, schema=pa.schema([("ticker", pa.string()), ("earnings_date", pa.date32()), ("latest_date", pa.date32()),
                                                  ("is_estimate", pa.bool_()), ("session", pa.string()), ("checked_at", pa.timestamp("us", "UTC"))]))
        store[t] = d.copy()
        return self
    def result(self): return self
    def query(self, sql):
        assert not any(w in sql.upper() for w in ("INSERT", "UPDATE ", "DELETE ", "DROP", "TRUNCATE"))
        self.d = (pd.DataFrame({"n": [len(store[U.TABLE])], "t": [store[U.TABLE]["ticker"].nunique()], "a": [1], "b": [2]}) if "COUNT(DISTINCT" in sql
                  else store[U.TABLE] if U.TABLE in sql
                  else pd.DataFrame({"ticker": names, "company_name": names, "sector": "x", "industry": "y", "delisted": False}) if "company_name" in sql
                  else pd.DataFrame({"ticker": ["T0"], "ts": [NOW], "ed": [today], "eps_estimate": 1.0, "reported_eps": 1.0, "surprise_pct": 0.0}) if "earnings_date" in sql
                  else pd.DataFrame({"ticker": names, "first_bar": today, "last_bar": today, "dollars": 1e7}))
        return self
    def to_dataframe(self): return self.d.copy()


bigquery.Client = Client
page = lambda t: pd.DataFrame({"ticker": t, "ts": [NOW + pd.Timedelta(days=30), NOW - pd.Timedelta(days=60)]})
assert U.main([], batch, one, page) == 0 and not store                               # trial writes nothing
assert U.main(["write"], batch, one, page) == 0 and len(store[U.TABLE]) == 201
limit = 100
assert U.main(["write"], batch, one, page) == 1 and len(store[U.TABLE]) == 201       # too few dates: table untouched
print("UPCOMING EARNINGS CHECKS PASSED")
