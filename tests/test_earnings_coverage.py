"""Offline checks of the earnings-date coverage report on hand-made dates (no BigQuery)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pandas as pd
from pipeline import earnings_coverage as E

today = pd.Timestamp("2026-12-24")
q = list(pd.date_range("2018-02-10", "2026-12-01", freq="91D"))
drop = lambda a, b: [d for d in q if not pd.Timestamp(a) <= d <= pd.Timestamp(b)]
dates = {
    "FULL": q + [pd.Timestamp("2027-02-01")], "STALE": [d for d in q if d < pd.Timestamp("2026-03-01")],
    "HOLE": drop("2025-10-01", "2025-12-31"), "OLD": drop("2022-01-01", "2022-06-30"),
    "HALF": q[::2], "ANCIENT": [d for d in q if d.year < 2020], "OLDCO": q,
}
earn = pd.DataFrame([(t, d) for t, x in dates.items() for d in x], columns=["ticker", "ed"])
earn["ts"] = pd.to_datetime(earn["ed"]).dt.tz_localize("America/New_York") + pd.Timedelta(hours=16)
earn["eps_estimate"], earn["reported_eps"], earn["surprise_pct"] = 1.0, 1.1, 10.0
names = ["FULL", "STALE", "HOLE", "OLD", "HALF", "ANCIENT", "NONE", "IPO", "NOBARS"]
prof = pd.DataFrame({"ticker": names, "company_name": names, "sector": "Tech", "industry": "Software"})
prof.loc[prof["ticker"] == "NONE", "company_name"] = "Renamed Inc"
bars = pd.DataFrame({"ticker": names[:-1], "first_bar": pd.Timestamp("2015-01-02"), "last_bar": today, "dollars": 3e7})
bars.loc[bars["ticker"] == "IPO", "first_bar"] = pd.Timestamp("2026-11-01")
c = E.classify(prof, bars, earn, today).set_index("ticker")
assert dict(c["group"]) == {
    "FULL": "complete", "STALE": "nothing recent", "HOLE": "holes in last 2 years", "OLD": "older holes only",
    "HALF": "complete", "ANCIENT": "nothing recent", "NONE": "no dates at all", "IPO": "new listing",
    "NOBARS": "no prices"}, c["group"]
assert c.at["HOLE", "probably_missing"] == 1 and c.at["OLD", "probably_missing"] == 2
assert bool(c.at["HALF", "twice_a_year"]) and str(c.at["FULL", "next_report"]) == "2027-02-01"
both = pd.concat([prof, pd.DataFrame({"ticker": ["OLDCO"], "company_name": ["Renamed Inc"]})])
r = E.renamed(both, c.reset_index(), earn)
assert list(zip(r["ticker"], r["other"])) == [("NONE", "OLDCO")], r


# whole report with a stand-in for BigQuery
class Q:
    def __init__(self, d): self.d = d
    def to_dataframe(self): return self.d.copy()


class Client:
    def __init__(self, **k): pass
    def query(self, sql):
        assert not any(w in sql.upper() for w in ("INSERT", "UPDATE ", "DELETE", "MERGE", "CREATE"))
        return Q(pd.DataFrame({"table_name": ["historical_earnings"], "column_name": ["ticker"], "data_type": ["STRING"],
                               "is_nullable": ["YES"]}) if "INFORMATION_SCHEMA" in sql
                 else both.assign(delisted=both["ticker"] == "OLDCO") if "company_name" in sql
                 else earn if "earnings_date" in sql else bars)


from google.cloud import bigquery
bigquery.Client = Client
assert E.main([]) == 0

# ── backfill trial run ──
from pipeline import earnings_backfill as B


def yahoo(t):
    """Full history for HOLE and STALE, dates a day off the stored ones; nothing for ANCIENT; an error for OLD."""
    if t == "OLD":
        raise ValueError("no")
    if t in ("ANCIENT", "NONE"):
        return None
    d = pd.DatetimeIndex([x + pd.Timedelta(days=1, hours=17) for x in q] + [pd.Timestamp("2027-02-01 08:00")])
    return pd.DataFrame({"ticker": t, "ts": d.tz_localize("America/New_York"), **{c: 1.0 for c in B.COLS}})


got, bad = B.fetch(["HOLE", "STALE", "OLD", "ANCIENT"], yahoo, 0)
assert set(got) == {"HOLE", "STALE"} and "ValueError" in bad["OLD"] and bad["ANCIENT"] == "nothing returned"
y = B.compare(pd.concat(got.values()), earn, today)
new = y[y["new"]]
lost = lambda t: sorted(set(q) - set(dates[t]))
for t in got:
    assert list(new[new["ticker"] == t]["date"]) == [d + pd.Timedelta(days=1) for d in lost(t)], t
assert (y[~y["new"] & y["past"]]["off"] == -1).all() and (y["date"] > today).sum() == 2
dup = pd.concat([earn, earn.iloc[[0, 1]], earn.iloc[[2]].assign(reported_eps=9.0),
                 earn.iloc[[3]].assign(ts=earn["ts"].iloc[3] + pd.Timedelta(hours=1))])
d = B.repeats(dup)
assert len(d) == 4 and list(d["identical"]) == [True, True, False, False] and list(d["same_figures"]) == [True, True, False, True], d
assert B.repeats(earn).empty
earn = dup
B.CONTROL = ["FULL"]
assert B.main([], yahoo, 0) == 0
B.CONTROL = ["ANCIENT"]
assert B.main([], yahoo, 0) == 1                       # Yahoo silent: stop instead of reporting "nothing to add"
print("EARNINGS COVERAGE CHECKS PASSED")
