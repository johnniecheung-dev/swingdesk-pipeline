"""The trailing stop on the watchlist chart: it only moves up, and an exit resets it."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from pipeline import history as H, watchlist as W

nan = float("nan")
#          warm-up  start  raw falls  raises  exit  under EMA20  restart lower
close = [10, 10,     12,    12,        13,     10,   11,          12]
raw =   [nan, 11,    10,    9,         10.5,   10,   9,           9]
ema =   [9, 9,       11,    11,        11,     11,   11.5,        11.5]
stop, out = W.trail_stop(close, raw, ema)
np.testing.assert_array_equal(stop, [nan, nan, 10, 10, 10.5, 10.5, nan, 9])
assert list(np.flatnonzero(out)) == [5]

def prices(seed, n=700):
    rng = np.random.default_rng(seed)
    c = 50 * np.exp(np.cumsum(rng.normal(0.001, 0.035, n)))
    return pd.DataFrame({"ticker": "T", "date": pd.bdate_range("2024-01-02", periods=n), "close": c,
                         "high": c * (1 + rng.uniform(0, .03, n)), "low": c * (1 - rng.uniform(0, .03, n)), "open": c,
                         "volume": 1e6, "rs_rating": 95.0, "rs_rating_3m": 95.0})

same = total = 0
for seed in range(40):
    p = prices(seed); bench = p.set_index("date")["close"]
    cd = H.series(p, bench)
    s, x, raw = cd["TrailStop"].to_numpy(), cd["trail_exit"].to_numpy(), cd["StopLoss"].to_numpy()
    on = ~np.isnan(s)
    assert x.any() and on.any()
    for i in range(1, len(s)):
        if on[i] and on[i - 1] and not x[i - 1]:
            assert s[i] >= s[i - 1], "the stop moved down"
    assert (s[on] >= raw[on] - 1e-9).all() and (cd["close"][x] < s[x]).all() and (cd["close"][on & ~x] >= s[on & ~x]).all()
    # a day's stop must not change when later days are added
    np.testing.assert_array_equal(H.series(p.iloc[:600], bench)["TrailStop"], s[:600])
    # the live chart starts ~24 months back, the past-day files ~33: the last 126 days should agree
    a = H.series(p.iloc[180:].reset_index(drop=True), bench)["TrailStop"].to_numpy()[-126:]
    same += np.isclose(a, s[-126:], equal_nan=True).sum(); total += 126
    ch = W._chart(H.series(p, bench))
    assert len(ch["tstop"]) == len(ch["d"]) and ch["tx"] == list(np.flatnonzero(x))
print(f"live and past-day charts agree on {same / total:.1%} of days")
assert same / total > 0.99
print("TRAILING STOP CHECKS PASSED")
