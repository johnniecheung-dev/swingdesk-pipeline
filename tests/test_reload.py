"""The LP ATR% range, and the Reload (RLD) signal: matches a plain day-by-day version of the rule, live and past-day charts agree."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from pipeline import config as C, history as H, watchlist as W


def plain(cd):
    """The rule written out one day at a time."""
    c, e20, s50, s200, atr, rs = (cd[k].to_numpy(float) for k in ("close", "EMA20", "SMA50", "SMA200", "ATR", W.RS_COL))
    x20, x50 = (c - e20) / atr, (c - s50) / atr
    avg = lambda x, i: x[i - 4:i + 1].mean()
    out, prev = [], False
    for i in range(len(c)):
        on = False
        if i >= 230:
            top = [avg(x20, j) for j in range(i - 20, i + 1)]
            k = top.index(max(top))
            on = (c[i] > s50[i] and c[i] >= s200[i] and 4 <= atr[i] / c[i] * 100 <= 6.5
                  and 0 < x20[i] <= 1.9 and x50[i] >= 0.1 and top[k] - min(top[k:]) >= 0.5
                  and avg(x20, i) > avg(x20, i - 1) > avg(x20, i - 2) and avg(x50, i) > avg(x50, i - 1) > avg(x50, i - 2)
                  and x20[i] >= avg(x20, i) and x50[i] >= avg(x50, i))
        if on and not prev and rs[i] >= 92:
            out.append(i)
        prev = on
    return out


total = lp_all = lp_kept = 0
for seed in range(40):
    rng = np.random.default_rng(seed)
    n = 700
    c = 50 * np.exp(np.cumsum(rng.normal(0.002, 0.028, n)))
    p = pd.DataFrame({"ticker": "T", "date": pd.bdate_range("2024-01-02", periods=n), "close": c, "open": c,
                      "high": c * (1 + rng.uniform(0, .03, n)), "low": c * (1 - rng.uniform(0, .03, n)), "volume": 1e7,
                      "rs_rating": rng.integers(88, 100, n).astype(float), "rs_rating_3m": 95.0})
    bench = p.set_index("date")["close"]
    cd = H.series(p, bench)
    got = [int(i) for i in np.flatnonzero(cd["new_reload"]) if i >= 231]
    want = [i for i in plain(cd) if i >= 231]
    assert got == want, (seed, got, want)
    total += len(got)
    # a day's signal must not change when later days are added
    np.testing.assert_array_equal(H.series(p.iloc[:600], bench)["new_reload"], cd["new_reload"][:600])
    assert W._chart(cd)["reload"] == list(np.flatnonzero(cd["new_reload"]))
    lp, a = cd["launch_pad"].to_numpy(bool), cd["ATR_PCT"].to_numpy()
    first = [i for i in range(n) if lp[i] and not (i and lp[i - 1])]
    assert list(np.flatnonzero(cd["new_launch_pad"])) == [i for i in first if 4 <= a[i] <= 6.5]
    lp_all += len(first); lp_kept += int(cd["new_launch_pad"].sum())
    recent, today = H._sig_strings(cd)
    has = today.fillna("").str.split("+").apply(lambda s: "RLD" in s)
    assert (has == cd["new_reload"]).all()
assert total > 100 and 0 < lp_kept < lp_all, (total, lp_kept, lp_all)
print("ok:", total, "Reload signals;", lp_kept, "of", lp_all, "LP runs start in the ATR% range")
