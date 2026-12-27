"""Offline check of pipeline.lp_new: the rule against a slow plain rewrite, and a full run with a fake BigQuery client."""
import contextlib
import io
import sys
import types

import numpy as np
import pandas as pd

from pipeline import history as H
from pipeline import lp_design as D
from pipeline import lp_new as L

rng = np.random.default_rng(7)
days = pd.bdate_range("2016-06-01", periods=1100)


def prices(k):
    r = 0.0015 + 0.026 * rng.standard_normal(len(days)) + 0.006 * np.sin(np.arange(len(days)) / 9 + k)
    c = 40 * np.exp(np.cumsum(r))
    o = np.concatenate([[c[0]], c[:-1]]) * (1 + 0.008 * rng.standard_normal(len(days)))
    w = 0.012 * np.abs(rng.standard_normal((2, len(days))))
    return pd.DataFrame(dict(ticker=f"T{k}", date=days, open=o, close=c, high=np.maximum(o, c) * (1 + w[0]),
                             low=np.minimum(o, c) * (1 - w[1]), rs_rating=95, rs_rating_3m=95, volume=1e6,
                             rs_change_20d_pct=0.0, company_name="x", sector="Tech", industry="y", specialty="z"))


raw = pd.concat([prices(k) for k in range(40)], ignore_index=True)
spy = raw[raw.ticker == "T0"].assign(ticker=L.C.RS_LINE_BENCHMARK, sector="Index")
raw = pd.concat([raw, spy], ignore_index=True)
bench = spy.set_index("date")["close"]


def slow(cd, look, mx):
    """The six rules written out one by one."""
    out = []
    A = [np.nan if i < 4 else cd.SMA50_ATR_Multiple[i - 4:i + 1].mean(skipna=False) for i in range(len(cd))]
    P = [np.nan if i < 4 else cd.ATR_PCT[i - 4:i + 1].mean(skipna=False) for i in range(len(cd))]
    for i in range(len(cd)):
        ok = i >= look + 4 and bool(cd.qualified[i])
        if ok:
            w, q = A[i - look:i + 1], P[i - look:i + 1]
            ok = not (np.isnan(w).any() or np.isnan(q).any())
        if ok:
            r, atr = cd.iloc[i], cd.ATR[i]
            k = w.index(max(w)); j = k + w[k:].index(min(w[k:])); m = q.index(max(q))
            ok = (0 < k < j < look and w[k] - w[j] >= 0.5 and w[-1] > w[-2] > w[-3] and 0 < w[-1] <= 2.5
                  and 0 < m < look and max(q) - min(q[:m + 1]) >= 0.1 and max(q) - q[-1] >= 0.1 and q[-1] < q[-2] < q[-3]
                  and 0 < (r.close - r.EMA20) / atr <= mx and (r.open - r.close) / atr < 0.5
                  and (r.open - cd.close[i - 1]) / atr < 1)
        out.append(ok)
    return np.array(out)


found = 0
for t in ("T1", "T2", "T3", "T4", "T5", "T6"):
    cd = H.series(raw[raw.ticker == t].sort_values("date"), bench).reset_index(drop=True)
    for look, mx in L.VARIANTS.values():
        fast = L.new_lp(cd, look, mx)
        assert (fast == slow(cd, look, mx)).all(), (t, look, mx)
        found += fast.sum()
        # no look-ahead: cutting the data off after a day doesn't change that day
        for i in np.flatnonzero(fast)[:3]:
            assert L.new_lp(cd.iloc[:i + 1], look, mx)[i]
assert found > 20, found

# every trade enters the day after its signal, above its stop
rows = pd.DataFrame(L.ticker_rows(cd, "T6", days[300]))
idx = {d.date(): i for i, d in enumerate(cd.date)}
for r in rows.itertuples():
    i = idx[r.date]
    lo = cd.low[i - 4:i + 1].min()
    want = cd.open[i + 1] if r.design != "BO" else max(cd.open[i + 1], cd.high[i - 4:i + 1].max())
    assert r.entry == want and np.isclose(r.risk_pct, (want - lo) / want * 100) and lo < want and cd.qualified[i]


class Client:
    def __init__(self, project=None): pass
    def query(self, sql):
        assert sql.lstrip().upper().startswith(("WITH", "SELECT"))            # reads only
        return types.SimpleNamespace(to_dataframe=lambda: raw.copy())


bq = types.ModuleType("google.cloud.bigquery"); bq.Client = Client
cloud = types.ModuleType("google.cloud"); cloud.bigquery = bq
google = types.ModuleType("google"); google.cloud = cloud
sys.modules.update({"google": google, "google.cloud": cloud, "google.cloud.bigquery": bq})
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    assert L.main(["3", "2020-03-31"]) == 0
text = buf.getvalue()
assert "Full years: 2017, 2018, 2019" in text and "NEW beat both" in text and "stop closer than 3%" in text, text[:900]

# the yearly verdict: strict win over both, and too few trades never counts
tr = pd.DataFrame([dict(design=d, date="2018-05-01", B_R=v) for d, v, n in
                   (("NEW", .3, 25), ("LP", .2, 25), ("BO", .1, 25)) for _ in range(n)]
                  + [dict(design=d, date="2019-05-01", B_R=v) for d, v, n in
                     (("NEW", .3, 19), ("LP", .2, 25), ("BO", .1, 25)) for _ in range(n)]
                  + [dict(design=d, date="2020-05-01", B_R=v) for d, v, n in
                     (("NEW", .3, 25), ("LP", .4, 25), ("BO", .1, 25)) for _ in range(n)])
v = L.year_table(tr, [2018, 2019, 2020], L.MAIN, need=("LP", "BO"))["NEW beat both"].tolist()
assert v == ["yes", "no (too few trades)", "no"], v

# the older design study still uses its own rules by default
assert D.compute_trades(raw[raw.ticker.isin(["T1", L.C.RS_LINE_BENCHMARK])], days[300])[0]["design"].isin(D.DESIGNS).all()
print("lp_new OK")
