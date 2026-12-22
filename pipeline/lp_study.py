"""Read-only study: how good is the Launch Pad (LP) entry signal, and do the test versions do better?

  python -m pipeline.lp_study [YEARS]      YEARS of signals to test, default 2 (the watchlist history)

Uses the same prices and indicator code as the 24-month watchlist history (history.series),
so a signal here is a day the stock was on the watchlist and the rule fired. Nothing is written
to BigQuery or the website. Tables go to the log / run Summary; every signal day is also saved
to lp_study_events.csv (uploaded as a run artifact by the workflow).

Outcome of each signal, entering at the NEXT day's open:
  r5 / r10 / r20   close 5 / 10 / 20 trading days after the signal day vs the entry
  MFE / MAE        best high / worst low over the next 20 days vs the entry
  stop             the chandelier stop on the signal day (22-day high − 3 × ATR), kept fixed
  R                entry − stop. +1R / +2R = high reached entry + 1R / 2R before the low hit the stop
                   (a day that touches both counts as stopped). Trade R = exit at the stop (or the
                   open, if it gaps below) when hit, else at the day-20 close, in units of R.
Trade R is left out when the stop is less than MIN_RISK_PCT below the entry (a tiny R makes huge,
meaningless R values).
Signals in the last 20 trading days have no full outcome yet and are left out of the 20-day columns.
The last HOLDOUT_MONTHS are reported separately as a check that was not looked at when choosing rules.
"""
import sys

import numpy as np
import pandas as pd

from . import breadth as BR
from . import config as C
from . import history as H
from . import watchlist as W
from .lp_explain import lp_checks
from .report import Report

HORIZON = 20
HOLDOUT_MONTHS = 6
COOLDOWN = 10
LOOK_N = 5          # tight bars / base window (same as LP_LOOKBACK_DAYS default)
MIN_RISK_PCT = 1.0  # trades whose stop is closer than this (% of entry) get no R

VARIANTS = {
    "LP": "current rule (live)",
    "LP+cd": f"current rule + {COOLDOWN}-bar cool-down",
    "LP2": "checks 1,2,3,5 + tight bars ≤ 0.75, base ≤ 2.0, ≤ 1.0 ATR above EMA20 today, cool-down",
    "LP2-loose": "same as LP2 with 0.85 / 2.5 / 1.25",
    "LP-D": "checks 1,2,3,5 + ≤ 1.25 ATR above EMA20 today (no calm check at all), cool-down",
    "LP-T": "checks 1,2,3,5 + tight bars ≤ 0.85 (check 4 replaced); no cool-down",
    "LP-T+E": "LP-T, skipping signals with earnings within 7 days",
    "LP-TB": "LP-T + base ≤ 2.5",
    "LP+T": "current LP signals where tight bars ≤ 0.85 (all current checks kept)",
}
OTHER = ["EPR", "BF", "PP"]
SIGNALS = list(VARIANTS) + OTHER
LIVE = ["LP", "EPR", "BF", "PP"]


def edge_cooldown(raw, cooldown=COOLDOWN):
    """First day of each run of True, at most one every `cooldown` bars (as the Pine script)."""
    r = np.asarray(pd.Series(raw).fillna(False).astype(bool))
    out = np.zeros(len(r), dtype=bool)
    last = None
    for i in range(len(r)):
        if r[i] and not (i > 0 and r[i - 1]) and (cooldown == 0 or last is None or i - last >= cooldown):
            out[i], last = True, i
    return out


def outcomes(o, h, l, c, stop, i):
    """Outcome of a signal on bar i (entry at the open of bar i+1)."""
    n = len(c)
    res = dict(entry=np.nan, r5=np.nan, r10=np.nan, r20=np.nan, mfe=np.nan, mae=np.nan,
               risk_pct=np.nan, hit1=np.nan, hit2=np.nan, stopped=np.nan, trade_r=np.nan)
    if i + 1 >= n or not np.isfinite(o[i + 1]) or o[i + 1] <= 0:
        return res
    e = o[i + 1]
    res["entry"] = e
    for k in (5, 10, 20):
        if i + k < n:
            res[f"r{k}"] = (c[i + k] / e - 1) * 100
    if i + HORIZON >= n:
        return res
    hh, ll = h[i + 1:i + HORIZON + 1], l[i + 1:i + HORIZON + 1]
    res["mfe"] = (np.nanmax(hh) / e - 1) * 100
    res["mae"] = (np.nanmin(ll) / e - 1) * 100
    s = stop[i]
    if not np.isfinite(s) or s >= e or (e - s) / e * 100 < MIN_RISK_PCT:
        return res                      # no usable risk (entry at, below or just above the stop)
    R = e - s
    res["risk_pct"] = R / e * 100
    hit1 = hit2 = stopped = False
    exit_px = c[i + HORIZON]
    for j in range(i + 1, i + HORIZON + 1):
        if l[j] <= s:
            stopped = True
            exit_px = min(o[j], s) if j > i + 1 else s
            break
        hit1 = hit1 or h[j] >= e + R
        hit2 = hit2 or h[j] >= e + 2 * R
    res.update(hit1=float(hit1), hit2=float(hit2), stopped=float(stopped), trade_r=(exit_px - e) / R)
    return res


def ticker_rows(cd, ticker, first_day, last_day=None):
    """One row per watchlist day of this ticker, with every signal flag, its setup numbers and outcome."""
    t = lp_checks(cd, strings=False)
    ok = {k: t[f"{k} ok"].to_numpy(bool) for k in "12345"}
    base = ok["1"] & ok["2"] & ok["3"] & ok["5"]
    c, e20 = cd["close"], cd["EMA20"]
    atr50 = cd["TR"].rolling(50, min_periods=50).mean()
    tight = (cd["TR"].rolling(LOOK_N, min_periods=LOOK_N).mean() / atr50).to_numpy()
    basew = ((cd["high"].rolling(LOOK_N, min_periods=LOOK_N).max()
              - cd["low"].rolling(LOOK_N, min_periods=LOOK_N).min()) / atr50).to_numpy()
    dist = ((c - e20) / cd["ATR"].replace(0, np.nan)).to_numpy()
    above = (c >= e20).to_numpy()
    with np.errstate(invalid="ignore"):
        def lp2(tm, bm, dm):
            return edge_cooldown(base & (tight <= tm) & (basew <= bm) & above & (dist <= dm))
        flags = {
            "LP": cd["new_launch_pad"].to_numpy(bool),
            "LP+cd": edge_cooldown(cd["launch_pad"]),
            "LP2": lp2(0.75, 2.0, 1.0),
            "LP2-loose": lp2(0.85, 2.5, 1.25),
            "LP-D": edge_cooldown(base & above & (dist <= 1.25)),
            "LP-T": edge_cooldown(base & (tight <= 0.85), cooldown=0),
            "LP-TB": edge_cooldown(base & (tight <= 0.85) & (basew <= 2.5), cooldown=0),
            "LP+T": cd["new_launch_pad"].to_numpy(bool) & (tight <= 0.85),
            "EPR": cd["new_epr"].fillna(False).to_numpy(bool),
            "BF": cd["new_bull_flag"].fillna(False).to_numpy(bool),
            "PP": cd["new_pocket_pivot"].fillna(False).to_numpy(bool),
        }
    if not (flags["LP2"] == t["new_LP2"].to_numpy(bool)).all():
        raise RuntimeError("LP2 here disagrees with lp_explain; fix lp_study.py")
    lp_edges = pd.Series(flags["LP"].astype(float))
    refire = (lp_edges.shift(1).rolling(HORIZON, min_periods=1).max().fillna(0) > 0).to_numpy()

    in_range = (cd["date"] >= first_day) & ((cd["date"] <= last_day) if last_day is not None else True)
    idx = np.flatnonzero(cd["qualified"].to_numpy(bool) & np.asarray(in_range, dtype=bool))
    if not len(idx):
        return []
    o, h, l, cl = (cd[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    stop = cd["StopLoss"].to_numpy(float)
    sector = cd["sector"].ffill().bfill()
    rows = []
    for i in idx:
        r = {"date": cd["date"].iat[i].date(), "ticker": ticker, "sector": sector.iat[i] or "Unknown"}
        r.update({k: bool(v[i]) for k, v in flags.items()})
        r.update(dist_atr=dist[i], tight=tight[i], base=basew[i], atr_rel=t["4 /avg20"].iat[i],
                 spread=t["5 spread_%"].iat[i], refire=bool(refire[i]))
        r.update(outcomes(o, h, l, cl, stop, i))
        rows.append(r)
    return rows


def compute_events(df, first_day, last_day=None):
    """df: query_sql result for the whole universe. Returns one row per (watchlist day, ticker)."""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in ["close", "high", "low", "open", "rs_rating", "rs_rating_3m", "volume", "rs_change_20d_pct"]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    bench = (df[df["ticker"] == C.RS_LINE_BENCHMARK][["date", "close"]]
             .drop_duplicates("date").set_index("date")["close"].sort_index())
    first_day = pd.Timestamp(first_day)
    rs_col = "rs_rating_3m" if C.RS_HORIZON == "3m" else "rs_rating"
    rows = []
    for ticker, data in df.groupby("ticker", sort=True):
        if (ticker == C.RS_LINE_BENCHMARK or len(data) < 60 or (data["sector"] == "Index").any()
                or not (data.loc[(data["date"] >= first_day)
                                 & ((data["date"] <= last_day) if last_day is not None else True), rs_col]
                        >= C.RS_THRESHOLD).any()):
            continue                     # never RS-qualified in the window: can't be on the watchlist
        cd = H.series(data.sort_values("date"), bench)
        rows.extend(ticker_rows(cd, ticker, first_day, last_day))
    return pd.DataFrame(rows)


# ── summaries ────────────────────────────────────────────────────────────
def _f(v, d=1, suffix=""):
    return "" if v is None or not np.isfinite(v) else f"{v:.{d}f}{suffix}"


def stats(g, months=None):
    full = g[g["r20"].notna()]
    rv = full[full["trade_r"].notna()]
    out = {
        "n": len(g),
        "n 20d": len(full),
        "avg r5": _f(g["r5"].mean(), 2, "%"),
        "avg r10": _f(g["r10"].mean(), 2, "%"),
        "avg r20": _f(full["r20"].mean(), 2, "%"),
        "median r20": _f(full["r20"].median(), 2, "%"),
        "win r20": _f((full["r20"] > 0).mean() * 100 if len(full) else np.nan, 0, "%"),
        "avg MFE": _f(full["mfe"].mean(), 1, "%"),
        "avg MAE": _f(full["mae"].mean(), 1, "%"),
        "stop hit": _f(rv["stopped"].mean() * 100 if len(rv) else np.nan, 0, "%"),
        "+1R first": _f(rv["hit1"].mean() * 100 if len(rv) else np.nan, 0, "%"),
        "+2R first": _f(rv["hit2"].mean() * 100 if len(rv) else np.nan, 0, "%"),
        "avg trade R": _f(rv["trade_r"].mean(), 2),
        "median R": _f(rv["trade_r"].median(), 2),
        "risk %": _f(rv["risk_pct"].median(), 1, "%"),
    }
    if months:
        out = {"per month": _f(len(g) / months, 1), **out}
    return out


def compare_table(ev, months):
    rows = []
    for name in SIGNALS:
        rows.append({"signal": name, **stats(ev[ev[name]], months)})
    rows.append({"signal": "all watchlist days", "per month": "", **stats(ev, None)})
    rows.append({"signal": "watchlist days, no live signal", "per month": "", **stats(ev[~ev[LIVE].any(axis=1)], None)})
    return pd.DataFrame(rows)


def bucket_table(ev, col, bins, labels):
    b = pd.cut(ev[col], bins=bins, labels=labels, right=True)
    rows = []
    for lab in labels:
        g = ev[b == lab]
        s = stats(g)
        rows.append({col: lab, **{k: s[k] for k in ("n", "n 20d", "avg r20", "win r20", "stop hit",
                                                     "+1R first", "avg trade R", "median R")}})
    g = ev[ev[col].isna()]
    if len(g):
        s = stats(g)
        rows.append({col: "n/a", **{k: s[k] for k in ("n", "n 20d", "avg r20", "win r20", "stop hit",
                                                       "+1R first", "avg trade R", "median R")}})
    return pd.DataFrame(rows)


def group_table(ev, col, top=None):
    rows = []
    keys = ev[col].fillna("unknown").value_counts()
    if top:
        keys = keys.head(top)
    for k in keys.index:
        s = stats(ev[ev[col].fillna("unknown") == k])
        rows.append({col: k, **{c: s[c] for c in ("n", "n 20d", "avg r20", "win r20", "stop hit",
                                                   "+1R first", "avg trade R", "median R")}})
    return pd.DataFrame(rows)


def variant_by(ev, col):
    rows = []
    for name in list(VARIANTS):
        g = ev[ev[name]]
        r = {"signal": name}
        for k in sorted(ev[col].fillna("unknown").unique()):
            s = stats(g[g[col].fillna("unknown") == k])
            r[f"{k}: n"] = s["n 20d"]
            r[f"{k}: avg R"] = s["avg trade R"]
        rows.append(r)
    return pd.DataFrame(rows)


def report(rep, ev, today, first_day, holdout_start):
    ev = ev.copy()
    d = pd.to_datetime(ev["date"])
    insample = ev[d < holdout_start]
    holdout = ev[d >= holdout_start]
    m_all = max(1.0, (today - first_day).days / 30.44)
    m_in = max(1.0, (holdout_start - first_day).days / 30.44)
    m_out = max(1.0, (today - holdout_start).days / 30.44)

    rep.table("Rules compared", pd.DataFrame(
        [{"signal": k, "rule": v} for k, v in VARIANTS.items()]
        + [{"signal": k, "rule": "live signal (for comparison)"} for k in OTHER]))
    rep.table(f"All {m_all:.0f} months ({first_day.date()} → {today.date()})", compare_table(ev, m_all))
    rep.table(f"First {m_in:.0f} months (use these to choose)", compare_table(insample, m_in))
    rep.table(f"Last {m_out:.0f} months (hold-out: check only)", compare_table(holdout, m_out))

    lp = insample[insample["LP"]]
    note = "Current LP signals, first part only (hold-out excluded)."
    rep.table("Current LP by distance above EMA20 on the signal day (× ATR)",
              bucket_table(lp, "dist_atr", [-np.inf, 0.5, 1.0, 1.25, 1.5, 2.0, np.inf],
                           ["≤0.5", "0.5–1.0", "1.0–1.25", "1.25–1.5", "1.5–2.0", ">2.0"]), note=note)
    rep.table("Current LP by tight bars (5-day avg range ÷ 50-day ATR)",
              bucket_table(lp, "tight", [-np.inf, 0.75, 0.85, 1.0, 1.2, np.inf],
                           ["≤0.75", "0.75–0.85", "0.85–1.0", "1.0–1.2", ">1.2"]), note=note)
    rep.table("Current LP by base (5-day high − low ÷ 50-day ATR)",
              bucket_table(lp, "base", [-np.inf, 2.0, 2.5, 3.0, 4.0, np.inf],
                           ["≤2.0", "2.0–2.5", "2.5–3.0", "3.0–4.0", ">4.0"]), note=note)
    rep.table("Current LP by ATR% ÷ its prior 20-day average",
              bucket_table(lp, "atr_rel", [-np.inf, 0.8, 0.9, 1.0, 1.15, np.inf],
                           ["≤0.8", "0.8–0.9", "0.9–1.0", "1.0–1.15", ">1.15"]), note=note)
    rep.table("Current LP by EMA10–EMA20 spread (% of price)",
              bucket_table(lp, "spread", [-np.inf, 1.0, 2.0, 3.0, np.inf],
                           ["≤1%", "1–2%", "2–3%", ">3%"]), note=note)
    rep.table("Current LP: first signal vs repeat within 20 bars",
              group_table(lp.assign(refire=lp["refire"].map({True: "repeat", False: "first"})), "refire"),
              note=note)
    rep.table("Current LP by market regime", group_table(lp, "regime"), note=note)
    rep.table("Current LP by days to next earnings", group_table(lp, "earn_bucket"), note=note)
    rep.table("Current LP by sector (12 largest)", group_table(lp, "sector", top=12), note=note)
    rep.table("Each version by market regime (first part): trades with a 20-day outcome, avg trade R",
              variant_by(insample, "regime"))


# ── market conditions (each known on the signal day) ────────────────────
MARKET_GROUPS = ["LP", "LP-T", "LP2-loose"]
STATE_ORDER = {
    "regime": ["BULLISH", "CHOPPY", "BEAR/RISK-OFF", "unknown"],
    "spy": ["SPY > 50d & 200d", "SPY > 200d, < 50d", "SPY < 200d", "n/a"],
    "health": ["strong (≥3%)", "ok (0–3%)", "weak (<0%)", "n/a"],
    "list_size": ["growing (>1.15×)", "normal", "shrinking (<0.85×)", "n/a"],
}


def spy_states(df):
    """{date: SPY trend state}, from the benchmark's closes in the price query."""
    b = df[df["ticker"] == C.RS_LINE_BENCHMARK].copy()
    b["date"] = pd.to_datetime(b["date"])
    s = b.drop_duplicates("date").set_index("date")["close"].astype(float).sort_index()
    m50, m200 = s.rolling(50).mean(), s.rolling(200).mean()
    st = pd.Series(np.select([s < m200, s < m50], ["SPY < 200d", "SPY > 200d, < 50d"], "SPY > 50d & 200d"),
                   index=s.index).where(m200.notna(), "n/a")
    return dict(zip(s.index.date, st))


def add_market(ev, spy_map):
    """Adds spy, health and list_size columns (regime is added in main)."""
    ev["spy"] = ev["date"].map(spy_map).fillna("n/a")
    days = np.array(sorted(ev["date"].unique()))
    daily = ev.groupby("date")["r20"].mean().reindex(days).to_numpy()
    # momentum health on day i: avg 20-day result of watchlist entries made on days i-40 .. i-21,
    # i.e. trades whose 20-day outcome had finished by day i (no look-ahead)
    health = np.full(len(days), np.nan)
    for i in range(40, len(days)):
        w = daily[i - 40:i - 20]
        if np.isfinite(w).any():
            health[i] = np.nanmean(w)
    hstate = np.select([np.isnan(health), health < 0, health < 3],
                       ["n/a", "weak (<0%)", "ok (0–3%)"], "strong (≥3%)")
    counts = ev.groupby("date").size().reindex(days)
    ratio = (counts / counts.rolling(60, min_periods=20).mean().shift(1)).to_numpy()
    sstate = np.select([np.isnan(ratio), ratio < 0.85, ratio > 1.15],
                       ["n/a", "shrinking (<0.85×)", "growing (>1.15×)"], "normal")
    pos = {d: i for i, d in enumerate(days)}
    ix = ev["date"].map(pos).to_numpy()
    ev["health_pct"] = health[ix]
    ev["health"] = hstate[ix]
    ev["list_size"] = sstate[ix]


def _cells(r, name, g):
    s = stats(g)
    r[f"{name} n"] = s["n 20d"]
    r[f"{name} r20"] = s["avg r20"]
    r[f"{name} R"] = s["avg trade R"]


def state_table(ev, col, holdout_start):
    per = np.where(pd.to_datetime(ev["date"]) < holdout_start, "first 18m", "last 6m")
    vals = ev[col].fillna("n/a")
    order = STATE_ORDER.get(col, sorted(vals.unique()))
    rows = []
    for p in ("first 18m", "last 6m"):
        for st in order + [v for v in sorted(vals.unique()) if v not in order]:
            g = ev[(per == p) & (vals == st)]
            if g.empty:
                continue
            r = {"period": p, col: st}
            _cells(r, "watchlist", g)
            for k in MARKET_GROUPS:
                _cells(r, k, g[g[k]])
            rows.append(r)
    return pd.DataFrame(rows)


def month_table(ev):
    m = pd.to_datetime(ev["date"]).dt.to_period("M").astype(str)
    rows = []
    for k in sorted(m.unique()):
        g = ev[m == k]
        r = {"month": k}
        _cells(r, "watchlist", g)
        for name in ("LP", "LP-T"):
            _cells(r, name, g[g[name]])
        rows.append(r)
    return pd.DataFrame(rows)


def market_report(rep, ev, holdout_start):
    cols = "columns: trades with a 20-day result (n), avg 20-day return (r20), avg trade R (R)"
    rep.table("Market regime (breadth dashboard, 3-day confirmed)", state_table(ev, "regime", holdout_start),
              note=cols)
    rep.table("SPY trend (close vs its 50- and 200-day averages)", state_table(ev, "spy", holdout_start),
              note=cols)
    rep.table("Momentum health (avg 20-day result of watchlist trades that finished in the last 20 days)",
              state_table(ev, "health", holdout_start), note=cols)
    rep.table("Watchlist size (stocks on the list vs its previous 60-day average)",
              state_table(ev, "list_size", holdout_start), note=cols)
    rep.table("Month by month (by signal month; the last month has few finished trades)", month_table(ev),
              note=cols, max_rows=200)



def year_table(ev):
    """Each calendar year: watchlist baseline and every LP version (20-day results)."""
    y = pd.to_datetime(ev["date"]).dt.year
    rows = []
    for yr in sorted(y.unique()):
        g = ev[y == yr]
        for name in ["watchlist"] + list(VARIANTS):
            sub = g if name == "watchlist" else g[g[name]]
            s = stats(sub)
            rows.append({"year": yr, "signal": name, "n 20d": s["n 20d"], "avg r20": s["avg r20"],
                         "win r20": s["win r20"], "stop hit": s["stop hit"], "avg trade R": s["avg trade R"],
                         "median R": s["median R"]})
    return pd.DataFrame(rows)


def year_wins(ev, min_n=20):
    """For each version: in how many years its avg trade R beat the current LP / the watchlist."""
    y = pd.to_datetime(ev["date"]).dt.year
    years = [yr for yr in sorted(y.unique()) if ev.loc[y == yr, "r20"].notna().any()]

    def avg_r(g):
        g = g[g["r20"].notna() & g["trade_r"].notna()]
        return g["trade_r"].mean() if len(g) >= min_n else np.nan

    base = {yr: avg_r(ev[y == yr]) for yr in years}
    lp = {yr: avg_r(ev[(y == yr) & ev["LP"]]) for yr in years}
    rows = []
    for name in VARIANTS:
        mine = {yr: avg_r(ev[(y == yr) & ev[name]]) for yr in years}
        ok = [yr for yr in years if np.isfinite(mine[yr])]
        rows.append({
            "signal": name,
            "years with ≥20 trades": len(ok),
            "beat LP (years)": "" if name == "LP" else sum(mine[yr] > lp[yr] for yr in ok if np.isfinite(lp[yr])),
            "beat watchlist (years)": sum(mine[yr] > base[yr] for yr in ok if np.isfinite(base[yr])),
            "worst year R": _f(min((mine[yr] for yr in ok), default=np.nan), 2),
            "avg R over years": _f(np.mean([mine[yr] for yr in ok]) if ok else np.nan, 2),
        })
    return pd.DataFrame(rows)


def earn_bucket(ev):
    days = (pd.to_datetime(ev["earnings"]) - pd.to_datetime(ev["date"])).dt.days
    return np.select([days.isna(), days <= 7, days <= 28], ["unknown", "≤7 days", "8–28 days"], "29+ days")


def add_derived(ev):
    """Versions that need data added after compute_events (earnings)."""
    ev["LP-T+E"] = ev["LP-T"] & (ev["earn_bucket"] != "≤7 days")


def main(argv):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    years = float(argv[0]) if argv and str(argv[0]).strip() else 2.0
    if not 1 <= years <= 25:
        raise SystemExit(f"years must be between 1 and 25, got {years}")
    # optional END date: test signals up to that day only (an older, untouched period); prices are
    # loaded 45 days past it so its last signals still get a 20-day outcome. No hold-out then.
    last_day = pd.Timestamp(argv[1]) if len(argv) > 1 and str(argv[1]).strip() else None
    if last_day is not None:
        today = last_day.normalize()
    first_day = (today - pd.DateOffset(months=int(round(years * 12)))).normalize()
    q_start = first_day - pd.Timedelta(days=H.WARMUP_DAYS)
    q_end = today + pd.Timedelta(days=45) if last_day is not None else today
    # same query as the watchlist backfill, over the chosen years (+ warm-up for SMA200 etc.)
    df = client.query(W.query_sql(f"{q_start:%Y-%m-%d}", f"{q_end:%Y-%m-%d}")).to_dataframe()
    n_price_rows = len(df)
    holdout_start = ((today + pd.Timedelta(days=1)) if last_day is not None
                     else (today - pd.DateOffset(months=HOLDOUT_MONTHS)).normalize())
    ev = compute_events(df, first_day, last_day)
    spy_map = spy_states(df)
    del df
    if ev.empty:
        rep.section("LP study", ["No watchlist days found."])
        rep.write()
        return 0

    try:
        ev = H.add_earnings(client, ev)
    except Exception as e:  # report and carry on without earnings
        rep.warning(f"Earnings lookup failed: {e}")
        ev["earnings"] = None
    ev["earn_bucket"] = earn_bucket(ev)
    add_derived(ev)

    try:
        raw = client.query(BR.q1_sql(f"{today:%Y-%m-%d}")).to_dataframe()
        raw, _ = BR.drop_partial_last_day(raw)
        b = BR.daily_breadth(raw)
        reg = BR._confirm_regime(BR._classify_regime(b), C.REGIME_CONFIRM_DAYS)
        regmap = dict(zip(b["date"].dt.date, reg))
    except Exception as e:
        rep.warning(f"Market regime lookup failed: {e}")
        regmap = {}
    ev["regime"] = ev["date"].map(regmap).fillna("unknown")
    add_market(ev, spy_map)

    # does the rebuilt LP match what the watchlist history table recorded?
    try:
        wl = client.query(f"""SELECT DISTINCT date, ticker FROM `{H.TABLE}`
                              WHERE date >= DATE '{first_day:%Y-%m-%d}' AND signal_today LIKE '%LP%'"""
                          ).to_dataframe()
        stored = set(zip(pd.to_datetime(wl["date"]).dt.date, wl["ticker"]))
        since = min(d for d, _ in stored) if stored else None     # the table only holds ~24 months
        lp_ev = ev[ev["LP"] & (ev["date"] >= since)] if since else ev.iloc[0:0]
        rebuilt = set(zip(lp_ev["date"], lp_ev["ticker"]))
        match = [f"LP signals in watchlist_daily (from {since}): {len(stored):,}; rebuilt here over the "
                 f"same days: {len(rebuilt):,}; "
                 f"in both: {len(stored & rebuilt):,}. Small differences are expected on live days "
                 "(the live page starts its EMAs at a different date)."]
    except Exception as e:
        match = [f"Could not compare with watchlist_daily: {e}"]

    rep.section("LP study", [
        f"Watchlist days {first_day.date()} → {today.date()}: {len(ev):,} stock-days, "
        f"{ev['ticker'].nunique():,} stocks, {ev['date'].nunique():,} trading days "
        f"({years:g} years; {n_price_rows:,} price rows loaded incl. warm-up).",
        "Older years mostly hold stocks that still exist today "
        "(survivorship), so absolute returns there are flattering. Compare versions with each other.",
        (f"Fixed period ending {today.date()}: no hold-out (the 'last months' tables are empty)."
         if last_day is not None else f"Hold-out starts {holdout_start.date()} (last {HOLDOUT_MONTHS} months)."),
        "Entry at the next day's open; returns are close-to-entry; R uses the chandelier stop "
        "on the signal day, kept fixed for 20 days. A day touching both stop and target counts as stopped.",
        *match,
    ])
    rep.table("Year by year: does each version beat the current LP every year? (avg trade R, years with ≥20 trades)",
              year_wins(ev))
    rep.table("Year by year: details", year_table(ev), max_rows=400)
    report(rep, ev, today, first_day, holdout_start)
    market_report(rep, ev, holdout_start)

    keep = ev[ev[SIGNALS].any(axis=1)]
    keep.to_csv("lp_study_events.csv", index=False)
    rep.section("Files", [f"lp_study_events.csv: {len(keep):,} signal days (run artifact)."])
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
