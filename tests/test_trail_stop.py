"""The EMA10 stop line on the watchlist chart: follows LP and RLD trades with the EMA_PCT exit."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from pipeline import history as H, watchlist as W

nan = float("nan")


def run(close, ema10, sig, open_=None, rs=95.0):
    n = len(close)
    d = pd.DataFrame({"open": open_ or [100.0] * n, "close": close, "EMA10": ema10, "SMA50": 1.0, "SMA200": 1.0,
                      "ATR_PCT": 5.0, "launch_pad": False, "new_reload": [i in sig for i in range(n)], W.RS_COL: rs})
    line, out, new = W.ema10_stop(d.astype({"close": float, "EMA10": float}))
    return np.round(line, 3).tolist(), list(np.flatnonzero(out)), new


eq = lambda a, b: np.testing.assert_allclose(a, b, equal_nan=True)
# bought at the open of day 1; the line keeps the highest EMA10; one close below is not enough, two are
line, out, new = run([100, 100, 104, 96, 100, 98, 97, 97], [100, 100, 104, 103, 103, 102, 101, 100], {0})
eq(line, [nan, 95, 98.8, 98.8, 98.8, 98.8, 98.8, nan]); assert out == [6] and not new
# 3% on days up 20% or more; below that the line stays where it was
line, out, _ = run([100, 100, 121, 119], [100, 100, 110, 112], {0})
eq(line, [nan, 95, 106.7, 106.7]); assert out == []
# after +20%, one close more than 8% below the line is enough
assert run([100, 100, 121, 96], [100, 100, 110, 110], {0})[1] == [3]
assert run([100, 100, 119, 96], [100, 100, 110, 110], {0})[1] == []
# a signal on the sell day starts the next trade; one during a trade does not
line, out, _ = run([100, 100, 90, 90, 100, 100], [100, 100, 100, 95, 95, 96], {0, 1, 3})
eq(line, [nan, 95, 95, 95, 90.25, 91.2]); assert out == [3]
# no trade: next open more than 5% lower, or RS too low; a signal on the last day is "new"
assert np.isnan(run([100] * 4, [100] * 4, {0}, [100.0, 94.0, 100.0, 100.0])[0]).all()
assert np.isnan(run([100] * 4, [100] * 4, {0}, rs=91.0)[0]).all()
assert run([100] * 4, [100] * 4, {3})[1:] == ([], True)


def prices(seed, n=700):
    rng = np.random.default_rng(seed)
    c = 50 * np.exp(np.cumsum(rng.normal(0.002, 0.028, n)))
    return pd.DataFrame({"ticker": "T", "date": pd.bdate_range("2024-01-02", periods=n), "close": c,
                         "high": c * (1 + rng.uniform(0, .03, n)), "low": c * (1 - rng.uniform(0, .03, n)), "open": c,
                         "volume": 1e6, "rs_rating": 95.0, "rs_rating_3m": 95.0})


def guide(close, marks, main=(), sold=(), new=False):
    n = len(close)
    d = pd.DataFrame({"open": 100.0, "close": close, "EMA10": 100.0, "trail_new": new,
                      "TrailStop": [90.0 if i in main else nan for i in range(n)], "trail_exit": [i in sold for i in range(n)]})
    line, out, last = W.guide_stop(d, pd.Series([i in marks for i in range(n)]))
    return line.tolist(), list(np.flatnonzero(out)), last


# the guide starts the day after a mark, stops when an LP / RLD line starts, and stays away while one runs
eq(guide([100] * 5, {0}, main={3, 4})[0], [nan, 95, 95, nan, nan])
eq(guide([100] * 5, {1}, main={0, 1, 2})[0], [nan] * 5)
eq(guide([100] * 5, {2}, main={0, 1, 2}, sold={2})[0], [nan, nan, nan, 95, 95])
assert guide([100, 100, 90, 90, 90], {0})[1] == [3]
assert guide([100] * 3, {2})[2] and not guide([100] * 3, {2}, new=True)[2] and not guide([100] * 3, {2}, main={2})[2]

same = total = trades = 0
for seed in range(40):
    p = prices(seed); bench = p.set_index("date")["close"]
    cd = H.series(p, bench)
    s, x = cd["TrailStop"].to_numpy(), cd["trail_exit"].to_numpy()
    trades += x.sum()
    assert not np.isnan(s[x]).any()
    for i in range(1, len(s)):               # never down within a trade
        assert np.isnan(s[i]) or np.isnan(s[i - 1]) or x[i - 1] or s[i] >= s[i - 1]
    gl = cd["GuideStop"].to_numpy()
    assert not (~np.isnan(gl) & ~np.isnan(s)).any() and np.isfinite(gl).any()
    np.testing.assert_array_equal(H.series(p.iloc[:600], bench)["GuideStop"], gl[:600])
    # a day's line must not change when later days are added
    np.testing.assert_array_equal(H.series(p.iloc[:600], bench)["TrailStop"], s[:600])
    # the live chart starts ~24 months back, the past-day files ~33: the last 126 days should agree
    a = H.series(p.iloc[180:].reset_index(drop=True), bench)["TrailStop"].to_numpy()[-126:]
    same += np.isclose(a, s[-126:], equal_nan=True).sum(); total += 126
    ch = W._chart(cd)
    assert len(ch["tstop"]) == len(ch["d"]) and ch["tx"] == list(np.flatnonzero(x)) and ch["tn"] in (0, 1)
    assert len(ch["g"]) == len(ch["d"]) and ch["gx"] == list(np.flatnonzero(cd["guide_exit"])) and ch["gn"] in (0, 1)
print(f"{trades} sells; live and past-day charts agree on {same / total:.1%} of days")
assert trades > 40 and same / total > 0.97
print("EMA10 STOP CHECKS PASSED")
