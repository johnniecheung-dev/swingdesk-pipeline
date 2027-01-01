"""The nightly run with every other step stubbed: when the earnings table is refreshed, and that it can't stop the site."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import types
import pandas as pd
import run_daily as R

log = {}
day = "2026-12-23"
rows = [{"Ticker": "AAA"}]
empty = types.SimpleNamespace(to_dataframe=lambda: pd.DataFrame(columns=["ticker", "extra_rows"]))
R.bigquery = types.SimpleNamespace(Client=lambda **k: types.SimpleNamespace(query=lambda sql: empty))
prices = pd.DataFrame({"ticker": ["AAA"], "date": [day], "close": [1.0]})
real = R.download                                      # keep the real result class, so changes to it show up here
R.download = types.SimpleNamespace(BLANK_REASON=real.BLANK_REASON, run=lambda *a, **k: real.DownloadResult(
    status="ok", prices=prices, start_date=pd.Timestamp(day), latest_date=pd.Timestamp(day), attempted=1, expected=1))
R.splits = types.SimpleNamespace(stored_closes=lambda *a: None, detect=lambda *a: pd.DataFrame())
R.upload = types.SimpleNamespace(run=lambda *a: {"rows": 1})
R.breadth = types.SimpleNamespace(run=lambda *a: ("{}", {"date": day, "dropped_partial_day": None}))
R.history = types.SimpleNamespace(save_live=lambda *a: 1, read_table=lambda *a: prices, query_prices=lambda *a: (prices, None),
                                  compute_all=lambda *a, **k: (None, {}), company_names=lambda c: {}, site_files=lambda *a: ({"history/dates.json": '{"dates": []}'}, 0))


def watch(client, end, dups, upcoming, caps):
    assert caps == {"AAA": (5, day)}
    log["upcoming"] = upcoming
    return "js", {"date": day, "earnings_missing": []}, rows


R.watchlist = types.SimpleNamespace(run=watch)
R.write_site = lambda files: log.update(site=sorted(files))


def go(*args, problem=None):
    log.clear()
    R.market_cap = types.SimpleNamespace(refresh=lambda c, d: (log.update(caps=d), (["x"], problem))[1],
                                         latest=lambda c, d: {"AAA": (5, day)}, for_watchlist=lambda c, s: {})
    R.earnings_upcoming = types.SimpleNamespace(
        refresh=lambda c: (log.update(refreshed=True), (["x"], problem))[1], stored_dates=lambda c, d: {"AAA": "2027-01-28"})
    R.momentum = types.SimpleNamespace(refresh=lambda c, d, on, caps, write: (
        log.update(momentum=(d, on, write, caps)), ({} if problem else {"history/momentum.json": "{}"}, ["x"], problem))[1],
        charts=lambda m, have, series, p, d: ({"charts/NEW.json": "{}"} if m else {}, [], None))
    sys.argv = ["run_daily.py", *args]
    code = R.main()
    assert code == 0 and log["site"] and log["upcoming"] == {"AAA": "2027-01-28"}, (args, code, log)
    assert (log.get("caps") == pd.Timestamp(day)) == ("refreshed" in log)
    assert log["momentum"] == (pd.Timestamp(day), {"AAA"}, "--no-write-bq" not in args, {"AAA": (5, day)})
    assert ("history/momentum.json" in log["site"]) == (problem is None)
    assert ("charts/NEW.json" in log["site"]) == (problem is None)
    return "refreshed" in log


assert go() is True                                   # nightly run
assert go(problem="Yahoo is down") is True            # a failed refresh: the website is still updated
assert go("--no-write-bq") is False                   # dry-run and site-only only read the table
assert go("--site-only") is False
print("DAILY EARNINGS CHECKS PASSED")
