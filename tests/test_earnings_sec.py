"""Offline checks of the SEC report-date search on hand-made filings (no SEC, no BigQuery)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pandas as pd
from google.cloud import bigquery
from pipeline import earnings_sec as S

D = pd.Timestamp


def F(rows):
    d = pd.DataFrame(rows, columns=["form", "filed", "event", "items"])
    d["filed"], d["event"] = pd.to_datetime(d["filed"]), pd.to_datetime(d["event"])
    d["accepted"] = d["filed"].dt.tz_localize(S.NY) + pd.Timedelta(hours=16)
    d["url"] = [f"u{k}" for k in range(len(d))]
    return d.sort_values("filed")


us = F([("8-K", "2026-02-05", "2026-02-04", "2.02,9.01"), ("10-K", "2026-02-20", "2025-12-31", ""),
        ("8-K", "2026-04-10", "2026-04-10", "2.02"), ("8-K", "2026-05-06", "2026-05-06", "2.02,7.01"),     # preliminary, then the results
        ("10-Q", "2026-05-08", "2026-03-31", ""), ("8-K", "2026-06-01", "2026-06-01", "5.02"),
        ("10-Q", "2026-08-07", "2026-06-30", ""),                                                          # no 8-K
        ("8-K", "2026-11-05", "2026-11-05", "2.02")])                                                      # 10-Q late, not filed yet
r = S.us_reports(us)
assert [(f"{o[0]:%m-%d}", o[1]) for o in r] == [("02-04", "8-K"), ("05-06", "8-K"), ("08-07", "10-Q/10-K"), ("11-05", "8-K alone")], r
hole = [(D("2026-02-04"), D("2026-08-07"))]
assert [o[0] for o in S.fill(r, hole, [D("2026-02-04"), D("2026-08-07")])] == [D("2026-05-06")]
assert S.fill(r, [(D("2025-12-01"), D("2026-08-07"))], [D("2026-05-20"), D("2026-02-10")]) == []           # near stored dates

cover = "<p>Form 20-F X Form 40-F</p>"
good = cover + "<h1>ACME reports second quarter 2026 results</h1> Revenue rose. Net income was 5. Revenue 9. EBITDA 3. Net profit 2."
assert S.score_text(good) >= 4
for bad in ("ACME will report its second quarter 2026 results on 5 August", "Transactions in own shares. Annual report. ",
            "ACME appoints a new director", "Notice of annual general meeting: annual results, net income, revenue, revenue"):
    assert S.score_text(cover + bad) < 4, bad
pages = {"u0": cover + "ACME will report its first quarter 2026 results on 5 May. Revenue. Net income.", "u1": good.replace("second", "first"),
         "u2": cover + "First quarter 2026 results presentation. Revenue", "u3": good, "u4": "x"}
fo = F([("6-K", "2026-04-20", None, ""), ("6-K", "2026-05-05", None, ""), ("6-K", "2026-05-07", None, ""), ("6-K", "2026-08-04", None, ""),
        ("6-K", "2026-09-01", None, "")])
span = [(D("2026-02-10"), D("2026-11-03"))]
got = S.foreign_reports(fo, span, pages.get, 91)
assert [o[0] for o in got] == [D("2026-05-05"), D("2026-08-04")], got
assert S.accuracy(got, [D("2026-05-05"), D("2026-08-07"), D("2026-10-30")], *span[0]) == (1, 1, 1, 0)
rows, note = S.one_stock("ACME", 1, span, [D("2026-02-10"), D("2026-11-03")], 91, D("2026-12-24"), lambda c: fo, pages.get)
assert len(rows) == 2 and note == ""
assert "ValueError" in S.one_stock("X", 1, span, [], 91, D("2026-12-24"), lambda c: (_ for _ in ()).throw(ValueError("no")), None)[1]

# whole trial run
q = list(pd.date_range("2018-02-10", "2026-12-01", freq="91D"))
earn = pd.DataFrame([(t, d) for t in ("FULL", "HOLE", "ODD") for d in q if not (t != "FULL" and D("2026-03-20") < d < D("2026-10-20"))], columns=["ticker", "ed"])
earn["ts"] = earn["ed"].dt.tz_localize("UTC")
earn[["eps_estimate", "reported_eps", "surprise_pct"]] = 1.0
names = ["FULL", "HOLE", "ODD"]


class Client:
    def __init__(self, **k): pass
    def query(self, sql):
        assert not any(w in sql.upper() for w in ("INSERT", "UPDATE ", "DELETE ", "CREATE"))
        self.d = (pd.DataFrame({"ticker": names, "company_name": names, "sector": "x", "industry": "y", "delisted": False}) if "company_name" in sql
                  else earn if "earnings_date" in sql else pd.DataFrame({"ticker": names, "first_bar": D("2015-01-02"), "last_bar": D("2026-12-23"), "dollars": 3e7}))
        return self
    def to_dataframe(self): return self.d.copy()


bigquery.Client = Client
filed = F([x for d in q if d >= S.E.START for x in (("8-K", d, d, "2.02"), ("10-Q", d + pd.Timedelta(days=2), d, ""))])
import contextlib, io
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    assert S.main([], lambda: {"FULL": 1, "HOLE": 2}, lambda c: filed, pages.get) == 0
out = buf.getvalue()
assert "2 dates found for 1 of them: 2 from 8-K" in out and "Fully fixed: 1 stocks" in out and "not in the SEC's ticker list" in out and "ESC " in out, out
assert "| US filings | 1 | 8 | 0 | 0 | 0 |" in out, out
print("SEC REPORT DATE CHECKS PASSED")
