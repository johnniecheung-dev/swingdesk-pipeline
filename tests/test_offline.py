"""Offline checks on synthetic prices (no BigQuery, no Yahoo)."""
import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from pipeline import breadth, watchlist, splits, config as C

rng = np.random.default_rng(1)
dates = pd.bdate_range("2023-06-01", "2026-12-18")

def synth(n=120):
    rows = []
    for i in range(n):
        t = "SPY" if i == 0 else f"T{i:03d}"
        drift = 0.0004 if i == 0 else rng.normal(0.0008, 0.001)
        vol = 0.01 if i == 0 else rng.uniform(0.02, 0.045)
        start = 0 if i < 100 else rng.integers(300, 700)       # some young tickers
        d = dates[start:]
        c = 50 * np.exp(np.cumsum(rng.normal(drift, vol, len(d))))
        h = c * (1 + rng.uniform(0, vol, len(d))); l = c * (1 - rng.uniform(0, vol, len(d)))
        o = (h + l) / 2
        rows.append(pd.DataFrame({"ticker": t, "date": d, "open": o, "high": h, "low": l, "close": c,
                                  "volume": rng.integers(1e5, 1e7, len(d)).astype(float)}))
    df = pd.concat(rows, ignore_index=True)
    # RS: percent rank of 63-day return per date (stand-in for the real RS)
    df["ret63"] = df.groupby("ticker")["close"].pct_change(63)
    df["rs_rating"] = (df.groupby("date")["ret63"].rank(pct=True) * 99).round()
    df["rs_rating_3m"] = df["rs_rating"]
    return df.drop(columns="ret63")

df = synth()

# ── watchlist ──
w = df.copy()
w["rs_change_20d_pct"] = w.groupby("ticker")["rs_rating"].transform(lambda s: (s - s.shift(20)) / s.shift(20) * 100)
w["company_name"] = w["ticker"]; w["sector"] = np.where(w["ticker"].isin(["SPY", "T002"]), "Index", "Technology"); w["industry"] = None; w["specialty"] = None
# a stale ticker that stopped trading 3 days ago with RS 99
stale = w[w.ticker == "T001"].copy(); w = w[~((w.ticker == "T001") & (w.date > dates[-4]))]
old_rs = watchlist.C.RS_THRESHOLD; watchlist.C.RS_THRESHOLD = 60; watchlist.C.ATR_PCT_MIN = 1.0
check, rows, charts = watchlist.compute(w)
assert "T001" not in charts, "stale ticker must not qualify"
assert "T002" not in charts, "index tickers must not qualify"
assert rows, "expected some qualifying tickers"
js = watchlist.to_js(check, rows, charts, {"T005"})
print("watchlist:", check.date(), len(rows), "rows; signals today:", sum(1 for r in rows if r["Signal_today"]))
ref = open("/home/user/site_orig/watchlist_data.js").read()
refd = json.loads(ref[len("window.WL="):].rstrip().rstrip(";"))
mine = json.loads(js[len("window.WL="):].rstrip().rstrip(";"))
assert set(mine) == set(refd), (set(mine), set(refd))
assert set(mine["rows"][0]) == set(refd["rows"][0]) | {"DollarVol"}, set(mine["rows"][0]) ^ set(refd["rows"][0])
rc = next(iter(refd["charts"].values())); mc = next(iter(mine["charts"].values()))
assert set(mc) == set(rc) | {"tstop", "tx"}, set(mc) ^ set(rc)
print("watchlist format matches the live file; chart bars:", len(mc["d"]), "(live:", len(rc["d"]), ")")
os.makedirs("/tmp/claude-0/s/971064817201/scratchpad/site_test", exist_ok=True)
open("/tmp/claude-0/s/971064817201/scratchpad/site_test/watchlist_data.js", "w").write(js)

# ── breadth ──
target = "2026-12-18"
first = pd.Timestamp(target) - pd.Timedelta(days=C.Q1_LOOKBACK_DAYS)
b = df[df.date >= first].sort_values(["ticker", "date"]).copy()
b["sector"] = np.where(b.ticker.str[-1].isin(list("02468")), "Technology", "Unknown")
g = b.groupby("ticker")["close"]
b["rn"] = b.groupby("ticker").cumcount() + 1
for n in (65, 21, 13, 1): b[f"ret_{n}d"] = g.pct_change(n) * 100
b["ma50"] = g.transform(lambda s: s.rolling(50).mean()); b["ma200"] = g.transform(lambda s: s.rolling(200).mean())
b["high_52w"] = g.transform(lambda s: s.rolling(252).max()); b["low_52w"] = g.transform(lambda s: s.rolling(252).min())
b["rs_max_cohort"] = b.groupby("ticker")["rs_rating"].transform(lambda s: s.rolling(20, min_periods=1).max())
b = b[(b.date >= pd.Timestamp(target) - pd.Timedelta(days=C.DISPLAY_DAYS + C.WARMUP_DAYS)) & b.ret_65d.notna()]
today = b[b.date == b.date.max()].copy()
today["vol_ma50"] = today["volume"] * 0.8
br, top20, sec = breadth.compute(b, today, target)
assert br.date.min() >= pd.Timestamp(target) - pd.Timedelta(days=C.DISPLAY_DAYS)
txt = breadth.to_json(br, top20, sec, "2026-12-19T00:00:00+00:00")
d = json.loads(txt)
live = json.loads(open("/home/user/site_orig/index.html").read().split('<script id="data" type="application/json">')[1].split("</script>")[0])
assert set(d["breadth"][0]) ^ set(live["breadth"][0]) <= {"count_up1", "count_dn1"}, set(d["breadth"][0]) ^ set(live["breadth"][0])
b1 = b[b.date == b.date.max()]   # 1-day 4% counts, checked against a direct count
assert d["breadth"][-1]["count_up1"] == int((b1.ret_1d >= 4).sum()) > 0
assert d["breadth"][-1]["count_dn1"] == int((b1.ret_1d <= -4).sum()) > 0
assert " LAG(close, 1) OVER w) * 100 AS ret_1d" in breadth.q1_sql(target)
if d["top20"]: assert set(d["top20"][0]) == set(live["top20"][0])
assert set(d["sectors"][0]) == set(live["sectors"][0])
print("breadth:", len(d["breadth"]), "days", d["breadth"][0]["date"], "→", d["breadth"][-1]["date"],
      "| top20:", len(d["top20"]), "| sectors:", d["sectors"], "| regime:", d["breadth"][-1]["regime"])
open("/tmp/claude-0/s/971064817201/scratchpad/site_test/data.json", "w").write(txt)

# ── split detection ──
new = pd.DataFrame({"ticker": ["AAA"] * 3 + ["BBB"] * 3, "date": pd.to_datetime(["2026-12-16", "2026-12-17", "2026-12-18"] * 2).date,
                    "close": [50, 51, 52, 100, 101, 50.4]})
stored = pd.DataFrame({"ticker": ["AAA"] * 3 + ["BBB"] * 3, "date": pd.to_datetime(["2026-12-15", "2026-12-16", "2026-12-17"] * 2).date,
                       "close": [99, 100, 102, 99, 100, 101]})
w0 = pd.Timestamp("2026-12-16").date()
f = splits.detect(new, stored, [{"ticker": "AAA", "date": w0, "ratio": "2:1"}], {"AAA": w0, "BBB": w0})
print(f.to_string()); assert set(f.check) == {"yahoo_event", "restated", "jump"}

# ── gap backfill (fake BigQuery + fake Yahoo) ──
from pipeline import download as D
class FakeJob:
    def __init__(self, df): self.df = df
    def to_dataframe(self): return self.df
class FakeClient:
    def query(self, sql):
        if "SELECT DISTINCT date" in sql:
            return FakeJob(pd.DataFrame({"date": pd.to_datetime(["2026-12-18","2026-12-17","2026-12-16","2026-12-15","2026-12-14",
                                                                   "2026-12-11","2026-12-10","2026-12-09","2026-12-08","2026-12-07"]).date}))
        if "company_profile" in sql:
            return FakeJob(pd.DataFrame({"ticker": ["SPY", "OLD", "GAP", "NEW", "^VIX"]}))
        if "MAX(date) AS last_date" in sql:
            return FakeJob(pd.DataFrame({"ticker": ["SPY", "OLD", "GAP", "VIX"],
                                         "last_date": pd.to_datetime(["2026-12-18","2026-12-18","2026-01-16","2026-12-18"]).date}))
        raise AssertionError(sql)
asked, reqs = {}, {}
def fake_fetch(t, start_ts, end_ts, today, drop):
    s0 = pd.Timestamp(start_ts, unit="s", tz="UTC").tz_convert("America/New_York").tz_localize(None).normalize()
    e0 = pd.Timestamp(end_ts, unit="s", tz="UTC").tz_convert("America/New_York").tz_localize(None).normalize()
    asked.setdefault(t, s0.date()); reqs.setdefault(t, []).append((str(s0.date()), str(e0.date())))
    d = pd.bdate_range(max(s0, pd.Timestamp("2016-12-01")), min(e0 - pd.Timedelta(days=1), pd.Timestamp("2026-12-21")))
    if len(d) == 0: return pd.DataFrame(), [], "no data"
    return pd.DataFrame({"date": d, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 100}), [], None
D.fetch_ticker = fake_fetch
D.C.RETRY_PASS_PAUSE_SEC = 0
r = D.run(FakeClient(), end_date="2026-12-21")
print("asked starts:", asked); print("backfilled:", r.backfilled); print("stale:", r.stale)
# new days only: the day after the last stored day (Fri 18 Dec -> from Sat 19 Dec)
assert reqs["OLD"] == [("2026-12-21", "2026-12-22")], reqs["OLD"]     # Monday only, no weekend days
assert reqs["GAP"] == [("2026-01-17", "2026-12-21"), ("2026-12-21", "2026-12-22")], reqs["GAP"]
assert asked["NEW"] <= (pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize() - pd.DateOffset(years=10)).date()
assert set(r.backfilled) == {"GAP", "NEW"} and not r.stale
assert r.prices[r.prices.ticker == "OLD"].date.min() == pd.Timestamp("2026-12-21").date()
assert "VIX" in set(r.prices.ticker)
assert r.success_rate == 1

# ── missed nights: one request per day, and never a stored day after a missing one ──
class Behind(FakeClient):
    def query(self, sql):
        if "MAX(date) AS last_date" in sql:
            return FakeJob(pd.DataFrame({"ticker": ["SPY", "OLD", "GAP", "NEW", "VIX"], "last_date": pd.to_datetime(["2026-12-18"] * 5).date}))
        return super().query(sql)
BAD = {}          # (ticker, day) -> error;  ("*", day) = every ticker
def fake_day(t, start_ts, end_ts, today, drop):
    days = pd.bdate_range(*[pd.Timestamp(x, unit="s", tz="UTC").tz_convert("America/New_York").tz_localize(None).normalize() for x in (start_ts, end_ts - 86400)])
    calls.append((t, [str(d.date()) for d in days]))
    if len(days) == 1:
        e = BAD.get((t, str(days[0].date())), BAD.get(("*", str(days[0].date()))))
        if e:
            df = pd.DataFrame(); df.attrs["blank_dates"] = [days[0].date()] if e == D.BLANK_REASON else []
            return df, [], e
    return pd.DataFrame({"date": days, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 100}), [], None
D.fetch_ticker = fake_day
def night(end, bad):
    global calls
    calls = []; BAD.clear(); BAD.update(bad)
    res = D.run(Behind(), end_date=end)
    got = {} if res.prices is None else {t: [str(x) for x in g.date] for t, g in res.prices.groupby("ticker")}
    return res, got
r, got = night("2026-12-22", {})                                   # Monday's run was missed
assert got["OLD"] == ["2026-12-21", "2026-12-22"] and all(len(d) == 1 for _, d in calls) and r.success_rate == 1
assert len(calls) == 2 + 5 * 2, len(calls)
r, got = night("2026-12-22", {("*", "2026-12-21"): "no data"})     # Monday was a holiday: not asked for again
assert got["OLD"] == ["2026-12-22"] and len(calls) == 2 + 5 and r.success_rate == 1
r, got = night("2026-12-22", {("OLD", "2026-12-21"): D.BLANK_REASON})   # one stock blank on the older day
assert "OLD" not in got and r.failed == {"OLD": D.BLANK_REASON} and got["GAP"] == ["2026-12-21", "2026-12-22"]
r, got = night("2026-12-22", {("OLD", "2026-12-22"): D.BLANK_REASON})   # ... or on the latest day
assert got["OLD"] == ["2026-12-21"] and r.failed == {"OLD": D.BLANK_REASON} and r.n_ok == 4
assert not r.prices.duplicated(["ticker", "date"]).any()
r, got = night("2026-12-22", {("*", "2026-12-22"): D.BLANK_REASON})     # latest day blank for all: the run must stop
assert r.success_rate == 0 and r.latest_date == pd.Timestamp("2026-12-22")
r, got = night("2026-12-24", {})                                   # 4 days missing: older days together, latest alone
assert [d for t, d in calls if t == "OLD"][-1] == ["2026-12-24"] and len([1 for t, _ in calls if t == "OLD"]) == 2 and len(got["OLD"]) == 4
assert night("2026-12-20", {})[0].status == "no_new_day" and not calls      # weekend
assert night("2026-12-21", {("*", "2026-12-21"): "no data"})[0].status == "no_new_day"   # holiday
# Yahoo answers with a bar of another day: the ticker is retried, counted as failed and named
def other_day(t, start_ts, end_ts, today, drop):
    df, sp, e = fake_day(t, start_ts, end_ts, today, drop)
    if t == "OLD" and str(df["date"].iloc[-1].date()) == wrong_day:
        df["date"] = pd.Timestamp("2026-12-18")
    return df, sp, e
D.fetch_ticker = other_day
wrong_day = "2026-12-21"
r, got = night("2026-12-21", {})
assert "OLD" not in got and list(r.failed) == ["OLD"] and "no price for 2026-12-21" in r.failed["OLD"], r.failed
assert len([1 for t, _ in calls if t == "OLD"]) == 2 and r.n_ok == 4 and r.success_rate == 0.8
wrong_day = "2026-12-22"                                            # ... on the latest of two missed days
r, got = night("2026-12-22", {})
assert got["OLD"] == ["2026-12-21"] and list(r.failed) == ["OLD"] and r.n_ok == 4
D.fetch_ticker = fake_day
print("CATCH-UP CHECKS PASSED")
print("ALL OFFLINE CHECKS PASSED")

# ── historical watchlist ──
from pipeline import history as Hm
first_day = check - pd.DateOffset(months=24)
hrows, series_all = Hm.compute_all(w, first_day)
hrows["earnings"] = pd.NaT; hrows["source"] = "backfill"   # as read back from BigQuery: missing dates are NaT
hrows.loc[hrows.index[::7], "earnings"] = pd.Timestamp("2027-01-28")
hrows["earnings"] = pd.to_datetime(hrows["earnings"])
assert not hrows.empty and hrows["date"].nunique() > 100, hrows["date"].nunique()
assert "T002" not in set(hrows["ticker"]), "index tickers must not be in history"
# the rebuilt list for the last day should mostly match the live list
last = hrows[hrows["date"] == check.date()]
live_set, hist_set = {r["Ticker"] for r in rows}, set(last["ticker"])
print(f"history: {len(hrows):,} rows over {hrows['date'].nunique()} days; last day live={len(live_set)} rebuilt={len(hist_set)} overlap={len(live_set & hist_set)}")
assert len(live_set & hist_set) >= 0.8 * len(live_set)
files, n_charts = Hm.site_files(hrows, rows, check.strftime("%Y-%m-%d"), series_all,
                                names=dict.fromkeys(hrows["ticker"], "A Company"))
for name, text in files.items():
    path = os.path.join("/tmp/claude-0/s/971064817201/scratchpad/site_test", name)
    os.makedirs(os.path.dirname(path), exist_ok=True); open(path, "w").write(text)
dates = json.loads(files["history/dates.json"])["dates"]
some = json.loads(files[f"history/{dates[200]}.json"])
trend = json.loads(files["history/sectors.json"])
assert trend["dates"] == dates[::-1]
assert sum(v[trend["dates"].index(dates[200])] for v in trend["sectors"].values()) == len(some["rows"])
assert set(some["rows"][0]) == set(refd["rows"][0]) | {"DollarVol"}, set(some["rows"][0]) ^ set(refd["rows"][0])
ch = json.loads(next(v for k, v in files.items() if k.startswith("charts/")))
assert set(ch) == set(rc) | {"tstop", "tx"}, set(ch) ^ set(rc)
sizes = [len(v) for k, v in files.items() if k.startswith("charts/")]
print(f"history files: {len(dates)} days, {n_charts} charts, avg chart {sum(sizes)/len(sizes)/1e3:.0f} KB")
print("HISTORY CHECKS PASSED")
