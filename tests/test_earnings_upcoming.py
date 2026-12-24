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

# ── nightly refresh: never raises, never spoils the table ──
c = Client()
assert "Not updated" in U.refresh(c, batch, one)[0][0] and U.refresh(c, batch, one)[1] and len(store[U.TABLE]) == 201
assert "did not answer" in U.refresh(c, lambda p: [], one)[1] and len(store[U.TABLE]) == 201
limit = 199                                                                          # T199 gets no answer: its stored date stays
lines, problem = U.refresh(c, batch, one)
assert problem is None and "200 of 250" in lines[0] and "1 earlier" in lines[0] and len(store[U.TABLE]) == 201, lines
got = U.stored_dates(c, today)
assert len(got) == 201 and got["T0"] == str(day(30)) and len(U.stored_dates(c, day(35))) == 1


class Broken(Client):
    def get_table(self, t): raise RuntimeError("no access")


assert U.stored_dates(Broken(), today) == {} and "no access" in U.refresh(Broken(), batch, one)[1]
del store[U.TABLE]
assert U.stored_dates(c, today) == {}

# ── watchlist: every row gets a date; Yahoo is asked only for signal stocks without one ──
from pipeline import watchlist as W
asked = []


def fake(upcoming):
    W.query_sql = lambda *a: "prices"
    W.compute = lambda df: (pd.Timestamp(today), [{"Ticker": "AAA", "Signal_today": "LP"}, {"Ticker": "BBB", "Signal_today": ""},
                                                  {"Ticker": "CCC", "Signal_today": "BF"}, {"Ticker": "DDD", "Signal_today": ""}], {})
    W.fetch_earnings = lambda t, d: (asked.append(t) or {x: None if x == "CCC" else "2027-03-03" for x in t}, [x for x in t if x == "CCC"])
    _, s, rows = W.run(type("X", (), {"query": lambda self, q: self, "to_dataframe": lambda self: None})(), today, (), upcoming)
    return {r["Ticker"]: r["Earnings"] for r in rows}, s


e, s = fake({"AAA": "2027-01-28", "BBB": "2027-02-02"})
assert e == {"AAA": "2027-01-28", "BBB": "2027-02-02", "CCC": None, "DDD": None} and asked == [["CCC"]]
assert s["with_earnings_date"] == 2 and s["earnings_missing"] == ["CCC"]
e, s = fake({})                                                                      # no table: works as it did before
assert e["AAA"] == "2027-03-03" and e["BBB"] is None and asked[-1] == ["AAA", "CCC"]
print("UPCOMING EARNINGS CHECKS PASSED")
