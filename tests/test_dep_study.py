"""Offline checks of the delayed-EP study on hand-made prices (no BigQuery)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from pipeline import dep_study as D

N, G = 260, 150                     # bars, gap bar
dates = pd.bdate_range("2025-10-01", periods=N)


def stock(name, path, gap_vol=8e6, base_vol=1.5e6, width=0.01):
    """20.0 before the gap; `path` = closes from the gap bar on (last value repeats)."""
    c = np.full(N, 20.0)
    c[G:] = [path[min(k, len(path) - 1)] for k in range(N - G)]
    o = c.copy(); h = c * (1 + width); l = c * (1 - width)
    h[:G] = 20.4; l[:G] = 19.6
    v = np.full(N, 1e6); v[G] = gap_vol; v[G + 1:] = base_vol
    return pd.DataFrame(dict(ticker=name, date=dates, open=o, high=h, low=l, close=c, volume=v,
                             rs_rating=85.0, rs_rating_3m=85.0, sector="Tech"))


base = [24.0] * 12
df = pd.concat([
    stock("SPY", [20.0]),
    stock("GOOD", base + [25.0 + 0.3 * k for k in range(60)]),   # breaks out on bar G+12 and runs
    stock("FAIL", base + [24.6, 21.5]),                          # triggers, then drops through the stop
    stock("FILL", [24.0, 23.5, 21.0, 24.0]),                     # gives back > half the gap: no DEP
    stock("PINNED", base + [25.0], width=0.002),                 # takeover-like: no DEP
    stock("LOWVOL", base + [25.0], gap_vol=2e6),                 # gap without volume: not a gap day
    stock("WET", base + [25.0 + 0.3 * k for k in range(60)], base_vol=5e6),  # volume never dries: LOOSE only
], ignore_index=True)
tr, gaps = D.compute(df, dates[100], dates[-1])
got = {d: set(g["ticker"]) for d, g in tr.groupby("design")}
assert set(gaps["ticker"]) == {"GOOD", "FAIL", "FILL", "PINNED", "WET"}, gaps
assert got["DEP"] == {"GOOD", "FAIL"}, got
assert got["LOOSE"] == {"GOOD", "FAIL", "WET"}, got
assert got["EP"] == {"GOOD", "FAIL", "PINNED", "WET"}, got   # FILL opens below its stop: no trade
dep = tr[tr["design"] == "DEP"].set_index("ticker")
g = dep.loc["GOOD"]
assert g["date"] == dates[G + 11].date() and g["bars"] == 12
assert np.isclose(g["entry"], 25.0) and np.isclose(g["stop"], 24 * 0.99)   # opened above the 24.24 buy-stop
assert np.isclose(g["A_pct"], ((25 + 0.3 * 19) / 25 - 1) * 100) and np.isclose(g["spy_pct"], 0)
f = dep.loc["FAIL"]
assert np.isclose(f["A_pct"], (21.5 / 24.6 - 1) * 100) and f["A_R"] < -1   # gapped through the stop

# no look-ahead: cutting off the future must not change signals or entries already made
cut = dates[G + 14]
tr2, _ = D.compute(df[df["date"] <= cut], dates[100], dates[-1])
key = ["design", "ticker", "date", "entry", "stop"]
a = tr[pd.to_datetime(tr["date"]) < cut][key].reset_index(drop=True)
pd.testing.assert_frame_equal(a, tr2[key].reset_index(drop=True))
D.verdict(tr)

# DEP-V: same as GOOD, but the breakout bar (G+12) has 3x the base volume; bought at the next open
vol = stock("VOL", base + [25.0 + 0.3 * k for k in range(60)])
vol.loc[G + 12, "volume"] = 4.5e6
tv, _ = D.compute(pd.concat([df[df["ticker"] == "SPY"], vol]), dates[100], dates[-1])
x = tv[tv["design"] == "DEP-V"]
assert len(x) == 1 and x.iloc[0]["date"] == dates[G + 12].date()
assert np.isclose(x.iloc[0]["entry"], 25.3) and np.isclose(x.iloc[0]["stop"], 24 * 0.99)
# DEP2: a one-day spike in the base blocks DEP-V but not DEP2; volume only has to beat the 5-day average
soft = stock("SOFT", base + [24.6] * 60)
soft.loc[G + 9, "high"] = 25.0
soft.loc[G + 12, "volume"] = 1.6e6
ts, _ = D.compute(pd.concat([df[df["ticker"] == "SPY"], soft]), dates[100], dates[-1])
y = ts[ts["design"] == "DEP2"]
assert len(y) == 1 and y.iloc[0]["date"] == dates[G + 12].date() and "DEP-V" not in set(ts["design"])
assert "GOOD" not in got.get("DEP2", set())                                # its volume only equals the average
# a first signal before first_day uses up the gap: no later signal may stand in for it
again = soft.copy()
again.loc[G + 12:, "close"] = [24.6 + 0.1 * k for k in range(N - G - 12)]
again.loc[G + 16, "volume"] = 4e6
for first, want in ((dates[100], [dates[G + 12].date()]), (dates[G + 14], [])):
    ta, _ = D.compute(pd.concat([df[df["ticker"] == "SPY"], again]), first, dates[-1])
    assert list(ta[ta["design"] == "DEP2"]["date"] if len(ta) else []) == want, (first, ta)

# DEP3, on SOFT: signal G+12 (close 24.6, low 24.354), bought at the next open 24.6
def dep3(d, reports=(), name="DEP3", first=dates[100]):
    t, _ = D.compute(pd.concat([df[df["ticker"] == "SPY"], d]), first, dates[-1], {"SOFT": pd.to_datetime(list(reports))})
    return t[t["design"] == name], t.attrs["blocked"]


run = soft.copy()                                   # after the signal it climbs 0.1 a day
run.loc[G + 12:, "close"] = run.loc[G + 12:, "open"] = [24.6 + 0.1 * k for k in range(N - G - 12)]
run.loc[G + 12:, "high"], run.loc[G + 12:, "low"] = run["close"][G + 12:] * 1.01, run["close"][G + 12:] * 0.99
z, _ = dep3(run)
assert len(z) == 1 and np.isclose(z.iloc[0]["stop"], 24.6 * 0.99) and np.isclose(z.iloc[0]["entry"], 24.7), z
assert z.iloc[0]["why"] == "60 days" and pd.isna(z.iloc[0]["report"]) and z.iloc[0]["try"] == 1
# report 9 trading days after the entry day: not bought; 10 days: bought, sold at the close before it
z, b = dep3(run, [dates[G + 13 + 9]])
assert b == 1 and not (pd.to_datetime(z["date"]) == dates[G + 12]).any()
z, b = dep3(run, [dates[G + 13 + 10]])
z = z.iloc[0]
assert b == 0 and z["why"] == "earnings" and z["B_days"] == 10 and np.isclose(z["B_pct"], (25.6 / 24.7 - 1) * 100)
assert z["report"] == dates[G + 23].date()
# a report on a Saturday counts as Monday: sold on Friday's close
sat = next(d for d in dates[G + 24:] if d.weekday() == 4)
z = dep3(run, [sat + pd.Timedelta(days=1)])[0].iloc[0]
assert dates[G + 13 + int(z["B_days"]) - 1] == sat
# the last bar before a report beyond the data still sells; a report on the signal day blocks
cut_run = run[run["date"] <= dates[G + 30]]
z = dep3(cut_run, [dates[G + 31]])[0].iloc[0]
assert z["why"] == "earnings" and z["B_days"] == 18
assert dep3(run, [dates[G + 12]])[1] == 1
# without the earnings rules the same report changes nothing
assert dep3(run, [dates[G + 23]], "DEP3, no earnings rules")[0].iloc[0]["why"] == "60 days"
# more than 10% above the gap-day close: not bought, except in the variant without the limit
far = soft.copy()
far.loc[G, "close"] = 22.3
assert dep3(far)[0].empty and len(dep3(far, name="DEP3, no 10% limit")[0]) == 1
# stopped out on G+14, new signal on G+17: one second try, never a third
two = soft.copy()
two.loc[G + 12, "low"] = 24.3                     # keeps the stop more than 1% away, so R counts
two.loc[G + 14, "low"] = 24.0
for k, px in ((17, 24.9), (18, 24.9), (20, 24.7), (21, 24.7), (22, 24.7), (23, 25.2), (24, 25.2)):
    two.loc[G + k, ["open", "high", "low", "close"]] = [px, px * 1.01, px * 0.99, px]
two.loc[G + 19, "low"] = 24.3
two.loc[[G + 17, G + 23], "volume"] = 1.8e6
z, _ = dep3(two)
assert list(z["try"]) == [1, 2] and list(z["why"]) == ["stop", "stop"], z.T
assert list(z["date"]) == [dates[G + 12].date(), dates[G + 17].date()]
assert z.iloc[1]["first_out"] == dates[G + 14].date() and np.isclose(z.iloc[1]["first_pct"], z.iloc[0]["B_pct"])
assert np.isclose(z.iloc[0]["B_R"], -1)
assert len(dep3(two, name="DEP3, no re-entry")[0]) == 1
# a first try before the window still counts as the first try
z, _ = dep3(two, first=dates[G + 15])
assert list(z["try"]) == [2]
# no look-ahead: the first try is the same when the data stops the day after its entry
z = dep3(two[two["date"] <= dates[G + 13]])[0]
assert len(z) == 1 and z.iloc[0]["why"] == "" and np.isclose(z.iloc[0]["entry"], 24.6)
ch = D.chart_export(pd.concat([df[df["ticker"] == "SPY"], two]), dep3(two)[0].assign(catalyst="earnings"))
assert [c["try"] for c in ch] == [1, 2] and ch[1]["fd"] == f"{dates[G + 14]:%Y-%m-%d}" and ch[0]["fd"] is None
assert ch[0]["d"][ch[0]["xi"]] == ch[1]["fd"] and np.isclose(ch[0]["xp"], ch[0]["stop"], rtol=1e-4)

ch = D.chart_export(pd.concat([df[df["ticker"] == "SPY"], vol]), x.assign(catalyst="earnings", why="", report=None, **{"try": 1}))[0]
assert ch["gi"] == 60 and ch["d"][ch["gi"]] == f"{dates[G]:%Y-%m-%d}" and ch["ei"] == ch["si"] + 1
assert ch["o"][ch["ei"]] == ch["entry"] and ch["xi"] == ch["ei"] + 59 and ch["c"][ch["xi"]] == ch["xp"]
print("DEP STUDY CHECKS PASSED")
