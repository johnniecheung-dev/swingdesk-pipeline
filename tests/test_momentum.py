"""Offline check of pipeline.momentum: a made-up market and a small stand-in for BigQuery."""
import json
import os
import re
import sys
import types

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from google.api_core.exceptions import Conflict, NotFound  # noqa: E402

from pipeline import momentum as M  # noqa: E402
from pipeline import rotation_test as R  # noqa: E402

T = pd.Timestamp
# ── the last trading day of a month, known on the day itself ─────────────
hol = {T(x) for x in ("2026-11-26 2026-12-25 2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 "
                      "2027-09-06 2027-11-25 2027-12-24 2028-01-17 2028-02-21 2028-04-14 2028-05-29 2024-03-29 2024-05-27 "
                      "2029-03-30 2029-05-28 2032-03-26 2032-05-31").split()}
for y, mo in [(y, mo) for y in (2024, 2027, 2028, 2029, 2032) for mo in range(1, 13)]:
    d = [x for x in pd.bdate_range(f"{y}-{mo:02d}-01", T(f"{y}-{mo:02d}-01") + pd.offsets.MonthEnd(0)) if x not in hol]
    assert [x for x in d if M.last_of_month(x)] == d[-1:], (y, mo)
assert M.last_of_month(T("2026-12-31")) and not M.last_of_month(T("2026-12-30"))

# ── made-up market ───────────────────────────────────────────────────────
rng = np.random.default_rng(3)
days = pd.DatetimeIndex([d for d in pd.bdate_range("2026-08-03", "2027-05-14") if d not in hol])
names = [f"S{i:03d}" for i in range(140)] + ["SPY", "QQQ", "GME", "IDX"]
frames = []
for i, t in enumerate(names):
    c = 50 * np.exp(np.cumsum(rng.normal(0.001, 0.01 + 0.0002 * (i % 40), len(days))))
    rs = np.clip(99 - (i * 7 % 23) + np.cumsum(rng.integers(-1, 2, len(days))), 1, 99)
    frames.append(pd.DataFrame({"ticker": t, "date": days.date, "open": c * (1 + rng.normal(0, .004, len(days))), "close": c,
                                "volume": 1e6 + i, "rs_rating": rs.astype(float) if t[0] == "S" and t != "SPY" else 99.0,
                                "rs_rating_3m": rng.integers(1, 99, len(days)).astype(float)}))
ALL = pd.concat(frames, ignore_index=True)
ALL["d"] = pd.to_datetime(ALL["date"])
profile = pd.DataFrame({"ticker": names, "sector": ["Index" if t in ("SPY", "QQQ", "IDX") else "Tech" for t in names],
                        "name": [None if t == "S003" else t + " Inc" for t in names], "industry": "Chips",
                        "specialty": [None if t == "S007" else "AI Chips" for t in names]})


class Client:
    """Answers the module's queries up to `now`; momentum_picks is kept per partition."""
    def __init__(self, now):
        self.now, self.parts, self.sql, self.data, self.break_pick, self.made = T(now), {}, [], ALL, False, False

    def query(self, sql):
        self.sql.append(sql)
        return types.SimpleNamespace(to_dataframe=lambda: self.answer(sql))

    def answer(self, sql):
        if "momentum_picks" in sql:
            if not self.made:
                raise NotFound("no table")
            return pd.concat(self.parts.values(), ignore_index=True)[M.COLUMNS] if self.parts else pd.DataFrame(columns=M.COLUMNS)
        if "company_profile" in sql:
            return profile.copy()
        lim = [T(x) for x in re.findall(r"DATE '(\d{4}-\d\d-\d\d)'", sql)]
        if "MAX(date)" in sql:
            x = self.data[(self.data.ticker == "SPY") & (self.data.d >= lim[0]) & (self.data.d <= self.now)]
            return pd.DataFrame({"d": [x.date.max()]})
        assert len(lim) == 2
        x = self.data[(self.data.d >= lim[0]) & (self.data.d <= min(lim[1], self.now))]
        if "DISTINCT date" in sql:
            return x[x.ticker == "SPY"][["date"]].copy()
        if "rs_rating" in sql:
            if self.break_pick:
                raise RuntimeError("quota")
            return x.drop(columns="d").copy()
        want = re.findall(r"'([A-Z0-9]+)'", sql.split("IN (")[1])
        return x[x.ticker.isin(want)][["ticker", "date", "open", "close"]].copy()

    def create_table(self, t, exists_ok=False):
        assert exists_ok; self.made = True

    def load_table_from_dataframe(self, df, dest, job_config):
        assert job_config.write_disposition in ("WRITE_EMPTY", "WRITE_TRUNCATE")
        part = dest.split("$")[1]
        assert set(pd.to_datetime(df["pick_day"]).dt.strftime("%Y%m%d")) == {part}
        if part in self.parts and job_config.write_disposition == "WRITE_EMPTY":
            raise Conflict("partition is not empty")
        self.parts[part] = df.copy()
        return types.SimpleNamespace(result=lambda: None)


CAPS = {t: (10 ** (8 + i % 5) * 3, "2026-12-31") for i, t in enumerate(names) if t != "S007"}


def run(c, day, **k):
    c.now = T(day)
    files, lines, problem = M.refresh(c, T(day), {"S000", "S007", "ZZZ"}, CAPS, **k)
    return (json.loads(files[M.FILE]) if files else None), lines, problem


# nothing before the first pick day
c = Client("2026-12-30")
assert run(c, "2026-12-30") == (None, ["No list yet."], None) and not c.parts
# trial / no-write never saves
assert run(c, "2026-12-31", write=False)[0] is None and not c.parts

# ── every night, one after the other ─────────────────────────────────────
night = {}
for d in days[days >= "2026-12-31"]:
    j, lines, problem = run(c, d)
    assert problem is None and j["asof"] == f"{d:%Y-%m-%d}", (d, lines)
    night[d] = j
    saved = {k: v.copy() for k, v in c.parts.items()}
assert sorted(c.parts) == ["20261231", "20270129", "20270226", "20270331", "20270430"]
assert not any(v["late"].any() for v in c.parts.values())
p0 = night[T("2026-12-31")]["size"]["50"]
assert p0["months"] == [] and p0["eq"] == [100.0] and p0["lists"][0]["bought"] is None and p0["worst"] == 0
assert all(r["open"] is None and r["share"] is None and r["last"] for r in p0["lists"][0]["rows"])
p1 = night[T("2027-01-04")]["size"]["50"]
assert p1["lists"][0]["bought"] == "2027-01-04" and len(p1["eq"]) == 2 and p1["months"][0]["part"]

# ── same picks and same equity as the backtest ───────────────────────────
m = R.build(ALL[ALL.d >= "2026-10-01"].drop(columns="d"))
sector = profile.set_index("ticker")["sector"].to_dict()
ex = R.not_stocks(m["close"].columns, sector)
assert {"SPY", "QQQ", "IDX", "GME"} <= ex and "S000" not in ex
cal = m["close"].index
R.FIRST_YEAR = 2027
final = night[days[-1]]
for n in (50, 30):
    S = final["size"][str(n)]
    for (r, a, b), x in zip(R.periods(cal), S["lists"]):
        assert [q["t"] for q in x["rows"]] == list(R.weights(R.not_stuck(R.candidates(m, r, a, sector, ex)), "ORIGINAL", n).index)
    eq, _ = R.simulate_keep(m, sector, ex, R.COST, n, R.not_stuck)
    assert [f"{d:%Y-%m-%d}" for d in eq.index] == final["days"] and np.allclose(S["eq"], eq * 100, atol=.006)
    assert abs(np.prod([1 + q["ret"] / 100 for q in S["months"]]) * 100 - S["eq"][-1]) < .1
    assert S["worst"] == round((eq / eq.cummax() - 1).min() * 100, 2)
    spy = m["close"]["SPY"]["2026-12-31":] / m["open"]["SPY"]["2027-01-04"]
    assert abs(S["spy"][-1] - spy.iloc[-1] * 100) < .01 and S["qqq"][0] == S["spy"][0] == 100
    for x in S["lists"]:                                      # shares add up to the account
        assert abs(sum(q["share"] for q in x["rows"]) - 100) < .5
    prev = {q["t"] for q in S["lists"][0]["rows"]}
    now = {q["t"] for q in S["lists"][1]["rows"]}
    assert set(S["lists"][1]["dropped"]) == prev - now and {q["t"] for q in S["lists"][1]["rows"] if q["new"]} == now - prev and prev - now
assert final["watchlist"] == [t for t in ("S000", "S007") if t in final["about"]] and "S003" in profile.ticker.values

assert all(v == ["" if t == "S003" else t + " Inc", "Chips", "" if t == "S007" else "AI Chips"] for t, v in final["about"].items())

assert final["caps"] == {t: CAPS[t][0] for t in final["about"] if t in CAPS}

# the evening a month ends: the new list waits, with what is held now; the finished month is no longer "so far"
w = night[T("2027-01-29")]["size"]["50"]
assert w["lists"][1]["bought"] is None and len(w["months"]) == 1 and not w["months"][0]["part"]
kept = [q for q in w["lists"][1]["rows"] if not q["new"]]
held = {q["t"]: q["share"] for q in w["lists"][0]["rows"]}
assert kept and all(q["share"] == held[q["t"]] for q in kept) and all(q["share"] is None for q in w["lists"][1]["rows"] if q["new"])
assert w["months"][0] == final["size"]["50"]["months"][0]

# ── a saved list never changes, even when the ratings are changed later ──
c.data = ALL.assign(rs_rating=100 - ALL["rs_rating"])
j, _, problem = run(c, days[-1])
assert problem is None and all(c.parts[k].equals(saved[k]) for k in saved)
assert [x["rows"][0]["t"] for x in j["size"]["50"]["lists"]] == [x["rows"][0]["t"] for x in final["size"]["50"]["lists"]]
c.data = ALL
try:
    M.save(c, M.pick(c, T("2027-01-29"), sector, days[-1])); raise SystemExit("overwrote a saved list")
except Conflict:
    pass

# ── a takeover stock is left out, and the newest list can be replaced only before its first open ──
assert M.first_open(T("2026-12-31")) == T("2027-01-04 09:30") and M.first_open(T("2027-01-29")) == T("2027-02-01 09:30")
rp = Client("2026-12-31")
run(rp, "2026-12-31")
before = list(rp.parts["20261231"]["ticker"])
gone = before[4]
stuck = ALL.copy()
w = (stuck.ticker == gone) & (stuck.d >= "2026-12-10")
stuck.loc[w, "close"] = 80 * (1 + 0.0005 * (np.arange(w.sum()) % 2))
rp.data = stuck
for when in ("2027-01-04 09:30", "2027-01-05 08:00"):
    try:
        M.repick(rp, T(when)); raise SystemExit("replaced a list after its first open")
    except RuntimeError as ex:
        assert "has started" in str(ex)
assert list(rp.parts["20261231"]["ticker"]) == before
lines = M.repick(rp, T("2027-01-04 09:29"))
after = list(rp.parts["20261231"]["ticker"])
assert gone not in after and after[:49] == [t for t in before if t != gone] and len(set(after)) == 50, lines
assert f"Out: {gone}" in lines and not rp.parts["20261231"]["late"].any() and "stays the same" in M.repick(rp, T("2027-01-02"))[0]
rp.now = T("2027-01-04")                                       # its first prices are loaded: too late, whatever the clock says
try:
    M.repick(rp, T("2027-01-01")); raise SystemExit("replaced a list that is trading")
except RuntimeError as ex:
    assert "has started" in str(ex)

# ── late lists: same stocks, marked late ─────────────────────────────────
late = Client("2027-02-10")
j, lines, problem = run(late, "2027-02-10")
assert problem is None and j["late"] == ["2026-12-31", "2027-01-29"]
for k in late.parts:
    assert list(late.parts[k]["ticker"]) == list(saved[k]["ticker"]) and late.parts[k]["late"].all()
# the trial shows the same without saving
tr = Client("2027-02-10")
data, lines, problem = M.update(tr, T("2027-02-10"), {"S000"}, trial=True)
assert data["caps"] == {} and j["caps"]
assert problem is None and data["size"] == j["size"] and not tr.parts and not tr.made and "(not saved)" in lines[0]

# ── trouble ──────────────────────────────────────────────────────────────
c.break_pick = True
del c.parts["20270430"]
j, lines, problem = run(c, days[-1])                        # a failed pick: the lists already saved are still shown
assert "quota" in problem and len(j["size"]["50"]["lists"]) == 4 and "20270430" not in c.parts
c.break_pick = False
half = ALL[~((ALL.d == "2027-04-30") & (ALL.ticker.str[1:].str.isdigit()) & (ALL.index % 2 == 0))].copy()
half.loc[(half.d == "2027-04-30") & (half.ticker < "S100"), "rs_rating"] = np.nan
c.data = half
_, _, problem = run(c, days[-1])
assert "RS rating" in problem and "20270430" not in c.parts
c.data = ALL
c.parts["20270331"] = c.parts["20270331"].iloc[:49]
j, lines, problem = run(c, days[-1])
assert j is None and "not 50 different" in problem

# a stock that stops trading, one with no bar on the buy day, and a split-sized jump
c2 = Client(days[-1])
t0 = list(saved["20261231"]["ticker"])
odd = ALL[~((ALL.ticker == t0[0]) & (ALL.d > "2027-01-12")) & ~((ALL.ticker == t0[1]) & (ALL.d == "2027-01-04"))].copy()
odd.loc[(odd.ticker == t0[2]) & (odd.d >= "2027-01-20"), ["open", "close"]] /= 2
c2.data = odd
j, lines, problem = run(c2, "2027-01-25")
rows = {q["t"]: q for q in j["size"]["50"]["lists"][0]["rows"]}
assert problem is None and rows[t0[0]]["last"] == round(float(ALL[(ALL.ticker == t0[0]) & (ALL.d == "2027-01-12")].close.iloc[0]), 2)
assert rows[t0[1]]["open"] is None and rows[t0[1]]["ret"] is None and rows[t0[1]]["share"] is None
assert any("splits" in x and t0[2] in x for x in lines)

# only reads, except through save()
assert not any(w in q.upper() for x in (c, late, tr) for q in x.sql for w in ("INSERT ", "MERGE ", "UPDATE ", "DELETE ", "CREATE "))

if len(sys.argv) > 1:                                         # page test: python tests/test_momentum.py <folder>
    for k, d in {"pending": "2026-12-31", "first": "2027-01-04", "mid": "2027-01-20", "change": "2027-01-29", "later": str(days[-1].date())}.items():
        json.dump(night[T(d)], open(os.path.join(sys.argv[1], k + ".json"), "w"))

# charts for listed stocks that never were on the watchlist
import numpy as np
from pipeline import config as C, watchlist as W
dd = pd.bdate_range("2025-06-02", periods=400); rng = np.random.default_rng(1)
def px(t, n=400):
    c_ = 50 * np.exp(np.cumsum(rng.normal(0, .02, n)))
    return pd.DataFrame({"ticker": t, "date": dd[-n:], "open": c_, "high": c_ * 1.01, "low": c_ * .99, "close": c_, "volume": 1e6, "rs_rating": 95.0,
                         "rs_rating_3m": 95.0, "rs_change_20d_pct": 0.0, "sector": "Tech", "industry": "I", "specialty": "G", "company_name": t})
pr = pd.concat([px(C.RS_LINE_BENCHMARK), px("NEWA"), px("BABY", 10), px("OTHER")]); mf = lambda ts: {M.FILE: json.dumps({"size": {"50": {"lists": [{"rows": [{"t": "OTHER"}]}, {"rows": [{"t": x} for x in ts]}]}}})}
files, ls, pb = M.charts(mf(["AAA", "NEWA", "BABY"]), {"charts/AAA.json": ""}, {}, pr, dd[-1])
assert list(files) == ["charts/NEWA.json"] and pb is None and "BABY" in ls[-1]
j = json.loads(files["charts/NEWA.json"]); assert len(j["d"]) >= 252 and j["d"][-1] == f"{dd[-1]:%Y-%m-%d}"
assert M.charts({}, {}, {}, pr, dd[-1]) == ({}, [], None) and M.charts(mf(["AAA"]), {"charts/AAA.json": ""}, {}, None, dd[-1]) == ({}, [], None)
assert M.charts({M.FILE: "{}"}, {}, {}, pr, dd[-1])[2]                  # a problem is reported, never raised
print("MOMENTUM CHECKS PASSED")
