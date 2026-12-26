"""Offline checks of the market cap table on hand-made Yahoo answers (no BigQuery, no Yahoo)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import datetime as dt
import json
import pandas as pd
import pyarrow as pa
from google.cloud import bigquery
from pipeline import history as H, market_cap as M

day = dt.date(2026, 12, 24)
at = lambda s: int(pd.Timestamp(s, tz=M.NY).timestamp())
q = lambda s, **k: {"symbol": s, "marketCap": 4.2e9, "sharesOutstanding": 1e8, "regularMarketPrice": 42.0,
                    "regularMarketTime": at("2026-12-24 13:00"), "currency": "USD", **k}      # half day: closes at 13:00
r = M.from_quote(q("A"), day)
assert r["market_cap"] == 4_200_000_000 and r["shares_outstanding"] == 10**8 and r["date"] == day
assert M.from_quote(q("A", regularMarketTime=at("2026-12-28 10:00")), day) is None            # a later session
assert M.from_quote(q("A", regularMarketTime=at("2026-12-23 16:00")), day) is None            # no trade that day
assert M.from_quote(q("A", currency="CAD"), day) is None and M.from_quote({"symbol": "A"}, day) is None
assert M.from_quote(q("A", marketCap=0), day) is None and M.from_quote(q("A", sharesOutstanding=None), day)["shares_outstanding"] is None

names = [f"T{k}" for k in range(250)]
limit, store, made = 240, {}, []
batch = lambda p: [q(t, sharesOutstanding=None if t == "T1" else 1e8) for t in p if int(t[1:]) < limit] + [q("OTHER")]


class Client:
    def __init__(self, **k): pass
    def create_table(self, t, exists_ok): assert exists_ok and t.time_partitioning.field == "date"; made.append(t)
    def load_table_from_dataframe(self, d, t, job_config):
        assert job_config.write_disposition == "WRITE_TRUNCATE" and t.startswith(M.TABLE + "$")       # one day, never the whole table
        pa.Table.from_pandas(d, schema=pa.schema([("date", pa.date32()), ("ticker", pa.string()), ("market_cap", pa.int64()), ("shares_outstanding", pa.int64())]))
        store[t.split("$")[1]] = d.copy()
        return self
    def result(self): return self
    def query(self, sql):
        assert not any(w in sql.upper() for w in ("INSERT", "UPDATE ", "DELETE ", "DROP", "TRUNCATE"))
        self.d = (pd.DataFrame({"ticker": names, "company_name": names, "sector": "x", "industry": "y", "delisted": False}) if "company_name" in sql
                  else pd.DataFrame({"n": [len(store["20261224"])], "t": [store["20261224"]["ticker"].nunique()], "s": [store["20261224"]["market_cap"].sum()]}) if "COUNT(DISTINCT" in sql
                  else pd.DataFrame({"d": [day]}) if "MAX(date)" in sql else pd.concat(store.values()))
        return self
    def to_dataframe(self): return self.d.copy()


c = Client()
bigquery.Client = Client
assert M.main([], batch) == 0 and not store and not made                              # trial writes nothing
assert M.main(["write"], batch) == 0 and len(store["20261224"]) == 240                # one-off save
limit = 190
assert M.main(["write"], batch) == 1 and len(store["20261224"]) == 240                # too few: error, not saved
limit = 240
store.clear()
lines, problem = M.refresh(c, pd.Timestamp(day), batch)
assert problem is None and "240 of 250" in lines[0] and list(store) == ["20261224"] and len(store["20261224"]) == 240
assert M.refresh(c, day, batch)[1] is None and len(store) == 1                        # same day again: replaced, not added
assert M.latest(c, day)["T0"] == (4_200_000_000, "2026-12-24") and M.for_watchlist(c, day)["2026-12-24", "T0"] == 4_200_000_000
limit = 190
assert "only 190" in M.refresh(c, day, batch)[1] and len(store["20261224"]) == 240    # too few: not saved
assert "for 2026-12-28" in M.refresh(c, dt.date(2026, 12, 28), batch)[1] and len(store) == 1     # Yahoo is on another day
assert "did not answer" in M.refresh(c, day, lambda p: [])[1]


class Broken(Client):
    def query(self, sql): raise RuntimeError("no access")


assert M.latest(Broken(), day) == {} and M.for_watchlist(Broken(), day) == {} and "no access" in M.refresh(Broken(), day, batch)[1]

# ── history day files: exact-day caps, the live day from the live rows, nothing before collection started ──
live = [{"Ticker": "AAA", "Date": "2026-12-24", "Sector": "x", "Earnings": None, "MarketCap": 7, "MarketCapDate": "2026-12-23"}]
assert "MarketCap" not in H.live_rows_to_table(live).columns                          # watchlist_daily keeps its columns
old = pd.concat([H.live_rows_to_table([{**live[0], "Date": d}]) for d in ("2026-12-22", "2026-12-23")])
f, _ = H.site_files(old, live, "2026-12-24", {}, {("2026-12-23", "AAA"): 6}, {"AAA": "Triple A Inc."})
assert all(json.loads(f[f"history/{d}.json"])["rows"][0]["Company"] == "Triple A Inc." for d in ("2026-12-22", "2026-12-24"))
got = {d: json.loads(f[f"history/{d}.json"])["rows"][0].get("MarketCap") for d in ("2026-12-22", "2026-12-23", "2026-12-24")}
assert got == {"2026-12-22": None, "2026-12-23": 6, "2026-12-24": 7}, got
print("MARKET CAP CHECKS PASSED")
