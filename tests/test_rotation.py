"""Offline check of pipeline.rotation_test on made-up prices."""
import sys
import types

import numpy as np
import pandas as pd

from pipeline import rotation_test as R

rng = np.random.default_rng(0)
days = pd.bdate_range("2014-08-01", "2022-03-15")
names = [f"S{i:03d}" for i in range(80)] + ["SPY", "GME", "RGC", "IAC", "DUP"]
sector = {t: ["Tech", "Energy", "Health", "Banks", "Retail", "Mining"][i % 6] for i, t in enumerate(names)}
frames = []
for i, t in enumerate(names):
    c = 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.01 + 0.0003 * (i % 40), len(days))))
    frames.append(pd.DataFrame({"ticker": t, "date": days.date, "open": c * 0.999, "close": c, "volume": 1e6 + i,
                                "rs_rating": float(99 - i % 14), "rs_rating_3m": float(i % 50)}))
df = pd.concat(frames, ignore_index=True)
src = df[df.ticker == "S000"]                                        # DUP is a copy of S000
for col in ["open", "close", "volume", "rs_rating", "rs_rating_3m"]:
    df.loc[df.ticker == "DUP", col] = src[col].values
df = df[~((df.ticker == "S001") & (pd.to_datetime(df.date) > "2016-06-10"))]   # stops mid-month
m = R.build(df)
cal = m["close"].index
base = {"SPY", "GME", "RGC", "IAC"}

ps = R.periods(cal)
assert cal[ps[0][1]] == pd.Timestamp("2015-01-01") and cal[ps[0][0]] == pd.Timestamp("2014-12-31")
assert all(cal[r].month != cal[a].month and cal[a].month == cal[b].month for r, a, b in ps) and ps[-1][2] == len(cal) - 1
r, a, b = ps[5]
d = R.candidates(m, r, a, sector, base)
assert ("S000" in d.index) != ("DUP" in d.index) and not base & set(d.index) and d.rs.is_monotonic_decreasing
wo, ws = R.weights(d, "ORIGINAL"), R.weights(d, "SMOOTH")
assert len(wo) == 30 and abs(wo.sum() - 1) < 1e-9
assert pd.Series([sector[t] for t in ws.index]).value_counts().max() <= 6
assert ws.max() <= 2 / 30 + 1e-12 and ws.sum() <= 1 + 1e-9

# nothing after the rank day may change the picks
m2 = {k: v.copy() for k, v in m.items()}
for v in m2.values():
    v.iloc[a:] = v.iloc[a:] * 7
assert R.candidates(m2, r, a, sector, base).equals(d)

# equity against a plain loop for ORIGINAL
eq, tr, held = R.simulate(m, sector, "ORIGINAL", base)
v = 1.0
for r, a, b in ps:
    w = R.weights(R.candidates(m, r, a, sector, base), "ORIGINAL")
    g = 0
    for t in w.index:
        p = m["close"][t].iloc[a:b + 1].dropna()
        if len(p) and np.isfinite(m["open"][t].iloc[a]):
            g += w[t] * (p.iloc[-1] / m["open"][t].iloc[a] * (1 - R.COST) ** 2 - 1)
    v *= 1 + g
    assert abs(eq[cal[b]] / v - 1) < 1e-9
assert eq.index.equals(cal[ps[0][0]:]) and eq.notna().all()
x = tr[(tr.ticker == "S001") & (tr.month == "2016-06")]
if len(x):
    s = m["close"]["S001"].dropna().iloc[-1] / m["open"]["S001"][:"2016-06-01"].iloc[-1]
    assert abs(x.ret.iloc[0] - (s * (1 - R.COST) ** 2 - 1)) < 1e-9
assert "S001" not in set(tr[tr.month > "2016-06"].ticker)

# verdict
i = pd.bdate_range("2014-12-31", "2026-12-24")
line = lambda x: pd.Series((1 + x) ** (np.arange(len(i)) / 261), index=i)
assert R.verdict(line(.15), line(.10))[0] and not R.verdict(line(.12), line(.10))[0]
crash = line(.20); crash.iloc[500:520] *= 0.5
assert not R.verdict(crash, line(.10))[0]

# whole report with a fake BigQuery client
queries = []


class Client:
    def __init__(self, project=None): pass
    def query(self, sql):
        queries.append(sql)
        out = pd.DataFrame({"ticker": names, "sector": [sector[t] for t in names]}) if "sector" in sql else df
        return types.SimpleNamespace(to_dataframe=lambda: out.copy())


import google.cloud  # noqa: E402
fake = types.ModuleType("google.cloud.bigquery"); fake.Client = Client
sys.modules["google.cloud.bigquery"] = fake; google.cloud.bigquery = fake
assert R.main([]) == 0
assert R.main(["drawdown"]) == 0                                     # also checks the P&L adds up
assert not any(w in q.upper() for q in queries for w in ("INSERT ", "MERGE ", "UPDATE ", "DELETE ", "CREATE "))
# top 50: 50 equal slots, 30 unchanged, same rule as written, and the report runs
b50 = R.simulate(m, sector, "ORIGINAL", base, top_n=50)
w50 = R.weights(d, "ORIGINAL", 50)
assert len(w50) == min(50, (d.rs >= R.RS_MIN).sum()) and np.allclose(w50, 1 / 50)
assert list(w50.index[:30]) == list(wo.index)
assert R.simulate(m, sector, "ORIGINAL", base, top_n=30)[0].equals(eq)
ix = pd.to_datetime(["2015-01-01", "2016-01-01", "2017-01-01"])
flat = lambda low, end: pd.Series([1.0, low, end], index=ix)
assert R.better_size(flat(.5, 1.5), flat(.6, 1.5))[0] and not R.better_size(flat(.5, 1.5), flat(.52, 1.5))[0]
assert not R.better_size(flat(.5, 1.5), flat(.6, 1.2))[0]
assert R.main(["top50"]) == 0

# KEEP at no cost against a plain loop, first open to first open; costs only lower it; no look-ahead
ek, new = R.simulate_keep(m, sector, base, 0.0, 50)
last_close, v = m["close"].ffill(), 1.0
for (r, a, b), nxt in zip(ps, ps[1:]):
    w = R.weights(R.candidates(m, r, a, sector, base), "ORIGINAL", 50)
    buy = m["open"].iloc[a][w.index].dropna()
    sell = m["open"].iloc[nxt[1]][buy.index].fillna(last_close.iloc[b][buy.index])
    c_end = last_close.iloc[b][buy.index]
    at_close = v * (1 + ((c_end / buy - 1) / 50).sum())
    assert abs(ek[cal[b]] / at_close - 1) < 1e-9
    v *= 1 + ((sell / buy - 1) / 50).sum()
kc = R.simulate_keep(m, sector, base, 0.005, 50)[0]
assert ek.index.equals(eq.index) and (kc <= ek + 1e-12).all() and kc.iloc[-1] < ek.iloc[-1]
assert 0 <= max(new[1:]) <= 50 and new[0] == len(R.weights(R.candidates(m, *ps[0][:2], sector, base), "ORIGINAL", 50))

# KEEP when the list changes every month, with costs, against a loop that tracks each holding's value
m3 = {k: v for k, v in m.items()}
m3["rs_rating"] = pd.DataFrame(rng.integers(85, 100, m["close"].shape), index=cal, columns=m["close"].columns).astype(float)
c3 = 0.004
e3, n3 = R.simulate_keep(m3, sector, base, c3, 30)
hold, spare = {}, 1.0                                                # ticker → value at the last close
for r, a, b in ps:
    pick = [t for t in R.weights(R.candidates(m3, r, a, sector, base), "ORIGINAL", 30).index
            if np.isfinite(m["open"][t].iloc[a])]
    now = {t: x * (m["open"][t].iloc[a] / last_close[t].iloc[r] if np.isfinite(m["open"][t].iloc[a]) else 1)
           for t, x in hold.items()}
    total = spare + sum(now.values())
    fee = c3 * sum(abs((total / 30 if t in pick else 0) - now.get(t, 0)) for t in set(pick) | set(now))
    slot = (total - fee) / 30
    spare = total - fee - slot * len(pick)
    hold = {t: slot * last_close[t].iloc[b] / m["open"][t].iloc[a] for t in pick}
    assert abs(e3[cal[b]] / (spare + sum(hold.values())) - 1) < 1e-9
assert min(n3[1:]) > 0 and e3.notna().all()

# stuck stocks: found only from the 10 days up to the rank day, skipped for the next in line
ms = {k: v.copy() for k, v in m.items()}
r, a, b = ps[5]
top = list(R.weights(R.candidates(m, r, a, sector, base), "ORIGINAL", 30).index)
t = top[3]
c = ms["close"][t].copy()
c.iloc[r - 12:] = c.iloc[r - 12] * 1.3 * (1 + 0.001 * (np.arange(len(c) - r + 12) % 2))        # jumps, then sits still
ms["close"][t] = c
ms = R.build(pd.concat([df[df.ticker != t], df[df.ticker == t].assign(close=c.reindex(pd.to_datetime(df[df.ticker == t].date)).values)]))
d0 = R.candidates(ms, r, a, sector, base); d1 = R.not_stuck(d0)
gone = [x for x in d0.index if x not in d1.index]                    # some made-up stocks are naturally this calm
by_hand = lambda x: ms["close"][x].iloc[r - 10:r + 1].pct_change().abs().dropna().median()
assert t in gone and len(gone) < len(d0) / 2 and abs(d0["move"][t] - by_hand(t)) < 1e-12
assert all(by_hand(x) < R.STUCK_MOVE for x in gone) and all(by_hand(x) >= R.STUCK_MOVE for x in d1.index)
assert list(R.weights(d1, "ORIGINAL", 30).index) == [x for x in d0.index if x not in gone and d0.rs[x] >= R.RS_MIN][:30]
assert R.simulate_keep(ms, sector, base, keep=R.not_stuck)[0].iloc[-1] != R.simulate_keep(ms, sector, base)[0].iloc[-1]
late = {k: v.copy() for k, v in ms.items()}
for v in late.values():
    v.iloc[a:] *= 3
assert R.not_stuck(R.candidates(late, r, a, sector, base)).equals(d1)
assert R.main(["stuck"]) == 0
# leader drawdown: fall from the 63-day peak, known at that day's close, old peaks forgotten
e = pd.Series([1.0, 2.0, 1.8, 1.79, 1.81] + [1.5] * 70); lo = R.below_peak(e)
assert list(lo[:5].round(4)) == [0, 0, -0.1, -0.105, -0.095] and lo.iloc[-1] == 0 and R.below_peak(e[:4]).equals(lo[:4])
assert R.main(["leaders"]) == 0
print("ROTATION CHECKS PASSED")
