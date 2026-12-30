"""Dollar-volume minimum and the DollarVol field, on made-up prices (no BigQuery)."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from pipeline import config as C, history as H, watchlist as W

days = pd.bdate_range("2024-01-01", "2026-12-18")
n = len(days)
wave = 1 + 0.03 * np.sin(np.arange(n))
close = np.linspace(50, 100, n) * wave


def stock(t, dollars):
    """A rising stock that trades `dollars` a day (a number, or one per day)."""
    return pd.DataFrame({"ticker": t, "date": days, "open": close, "high": close * 1.03, "low": close * 0.97, "close": close,
                         "volume": dollars / close, "rs_rating": 95.0, "rs_rating_3m": 95.0, "rs_change_20d_pct": 0.0,
                         "company_name": t, "sector": "Index" if t == "SPY" else "Technology", "industry": "X", "specialty": "Y"})


last20 = np.where(np.arange(n) >= n - 20, 1.0, 0.0)
gap = np.full(n, 30e6); gap[-3:-1] = np.nan
C.DOLLAR_VOL_MIN, C.DOLLAR_VOL_DAYS = 8_000_000, 20
df = pd.concat([stock("SPY", 1e9), stock("BIG", 50e6), stock("EDGE", 8.0001e6), stock("THIN", 7.9e6),
                stock("WOKE", 1e6 + 11e6 * last20), stock("FADED", 50e6 - 45e6 * last20), stock("GAP", gap),
                stock("NOVOL", np.full(n, np.nan))], ignore_index=True)

day, rows, charts = W.compute(df)
got = {r["Ticker"]: r["DollarVol"] for r in rows}
assert set(got) == {"BIG", "EDGE", "WOKE", "GAP"} == set(charts), got
assert got["BIG"] == 50_000_000 and got["WOKE"] == 12_000_000 and got["GAP"] == 30_000_000, got
crit = json.loads(W.to_js(day, rows, charts, set())[len("window.WL="):].rstrip().rstrip(";"))["criteria"]
assert crit["dvol"] == 8_000_000 and crit["dvolCaution"] == C.DOLLAR_VOL_CAUTION

# rebuilt days follow the same rules, using each day's own average
t, series = H.compute_all(df, days[-60])
by_day = t.groupby("date")["ticker"].agg(set)
assert by_day.iloc[-1] == set(got), by_day.iloc[-1]
assert "FADED" in by_day.iloc[0] and "WOKE" not in by_day.iloc[0] and not {"THIN", "NOVOL"} & set(t["ticker"])
assert series["THIN"]["qualified"].iloc[-1]       # charts and study modes keep them

# a stored day keeps a stock that would be left out now, with its dollar volume and chart
first = t["date"].min()
old = t[t["date"] == first].copy()
old = pd.concat([old, old.iloc[:1].assign(ticker="THIN")], ignore_index=True).assign(earnings=None, source="live")
files, _ = H.site_files(old, rows, f"{day:%Y-%m-%d}", series)
past = {r["Ticker"]: r.get("DollarVol") for r in json.loads(files[f"history/{first}.json"])["rows"]}
assert past["THIN"] == 7_900_000 and past["FADED"] == 50_000_000 and "charts/THIN.json" in files, past
now = {r["Ticker"]: r["DollarVol"] for r in json.loads(files[f"history/{day:%Y-%m-%d}.json"])["rows"]}
assert now == got, now
print("LIQUIDITY CHECKS PASSED")
