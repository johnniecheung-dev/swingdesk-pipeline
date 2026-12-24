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
assert D.chart_export(pd.concat([df[df["ticker"] == "SPY"], vol]), tv[tv["design"] == "DEP2"].assign(catalyst=""), x)[0]["od"] == f"{dates[G + 12]:%Y-%m-%d}"
# a first signal before first_day uses up the gap: no later signal may stand in for it
again = soft.copy()
again.loc[G + 12:, "close"] = [24.6 + 0.1 * k for k in range(N - G - 12)]
again.loc[G + 16, "volume"] = 4e6
for first, want in ((dates[100], [dates[G + 12].date()]), (dates[G + 14], [])):
    ta, _ = D.compute(pd.concat([df[df["ticker"] == "SPY"], again]), first, dates[-1])
    assert list(ta[ta["design"] == "DEP2"]["date"] if len(ta) else []) == want, (first, ta)
ch = D.chart_export(pd.concat([df[df["ticker"] == "SPY"], vol]), x.assign(catalyst="earnings"))[0]
assert ch["gi"] == 60 and ch["d"][ch["gi"]] == f"{dates[G]:%Y-%m-%d}" and ch["ei"] == ch["si"] + 1
assert ch["o"][ch["ei"]] == ch["entry"] and ch["xi"] == ch["ei"] + 59 and ch["c"][ch["xi"]] == ch["xp"]
print("DEP STUDY CHECKS PASSED")
