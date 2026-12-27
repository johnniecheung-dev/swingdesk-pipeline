"""Read-only study: new Launch Pad designs, each with its own entry and stop, under three exit plans.

  python -m pipeline.lp_design [YEARS] [END]     YEARS of signals (default 5); END = last signal day
                                                 (blank = today). Nothing is written anywhere.

All numbers below were fixed BEFORE the study was run (agreed with the owner 2026-12-22).

Uptrend (used by LP-U, LP-B, LP-BV):
  EMA20 > EMA50, EMA50 higher than 10 days ago, close within 25% of its 126-day (6-month) high.

Designs. The signal day is a watchlist day (history.series 'qualified'):
  LP-U   owner's design, signal at the close, buy the next open:
         uptrend; ATR% lower than 5 days ago; ×ATR from EMA20 up from yesterday and above its 5-day
         average; ×ATR from SMA50 above its 5-day average; 0 ≤ ×ATR from EMA20 ≤ 1.5;
         ×ATR from SMA50 ≤ 3. First day of each run.
  LP-B   pad + breakout: pad on the signal day = uptrend, 5-day high − low ≤ 2.5 × 50-day ATR,
         5-day low no more than 1 ATR below EMA20. Buy-stop next day at the 5-day high (or the open,
         if it gaps above). No trade if not triggered.
  LP-BV  pad yesterday, then today closes above yesterday's 5-day high on volume ≥ 1.5 × its prior
         50-day average; buy the next open.
  BO     yardstick: buy-stop at the 5-day high on ANY watchlist day, no setup rules.
  LP     the current live rule, buy the next open.
  LP-B, LP-BV and BO: at most one entry every 10 bars per stock. LP-U and LP: first day of each run.

Initial stop for every design: the lowest low of the 5 days up to the signal day (the pad low),
triggered by a low below it. 1R = entry − that stop (trades with R < 1% of entry get no R).

Exit plans, all from the entry day:
  A  hold 20 days: stop, else the close on the 20th day.
  B  stop until the high reaches +1R; from the next day also exit on a close below EMA10; max 60 days.
  C  exit on the first close below EMA10 (no hard stop); max 60 days. R uses the same 1R as A/B.
A stop day exits at the stop, or at the open if it gaps below. On the entry day itself a low below
the stop counts as stopped at the stop.

Pass bar (fixed in advance): with plan B, higher average trade R than BOTH LP and BO in at least
7 of the 11 years 2016–2026 (two runs), with at least 10 signals a month.
"""
import sys

import numpy as np
import pandas as pd

from . import config as C
from . import history as H
from . import watchlist as W
from .report import Report

DESIGNS = ["LP-U", "LP-B", "LP-BV", "BO", "LP"]
PLANS = ["A", "B", "C"]
PAD_N = 5
SPACING = 10
HOLD_A = 20
MAX_HOLD = 60
MIN_RISK_PCT = 1.0
MIN_YEAR_DAYS = 120          # leave out stub years (a few days at a period's edge)
PASS_YEARS = 7


def spaced(cand, gap=SPACING):
    """Keep True bars at least `gap` bars after the previous kept one."""
    out = np.zeros(len(cand), dtype=bool)
    last = -10 ** 9
    for i in np.flatnonzero(cand):
        if i - last >= gap:
            out[i], last = True, i
    return out


def first_of_run(x):
    x = np.asarray(x, dtype=bool)
    return x & ~np.concatenate([[False], x[:-1]])


def signals(cd):
    """Per bar: the five designs' signal flags and, per design, (entry bar offset, entry price) rules."""
    c, h, l, o = (cd[k].to_numpy(float) for k in ("close", "high", "low", "open"))
    s = lambda a: pd.Series(a)                                         # noqa: E731
    e10, e20, e50 = cd["EMA10"], cd["EMA20"], cd["EMA50"]
    atr = cd["ATR"].replace(0, np.nan)
    atr50 = cd["TR"].rolling(50, min_periods=50).mean()
    hi5 = cd["high"].rolling(PAD_N, min_periods=PAD_N).max()
    lo5 = cd["low"].rolling(PAD_N, min_periods=PAD_N).min()
    hi126 = cd["high"].rolling(126, min_periods=60).max()
    up = (e20 > e50) & (e50 > e50.shift(10)) & (cd["close"] >= 0.75 * hi126)
    x20 = (cd["close"] - e20) / atr
    x50 = pd.Series(cd["SMA50_ATR_Multiple"], index=cd.index)
    atrp = cd["ATR_PCT"]
    with np.errstate(invalid="ignore"):
        lpu = (up & (atrp < atrp.shift(5)) & (x20 > x20.shift(1)) & (x20 > x20.rolling(5).mean())
               & (x50 > x50.rolling(5).mean()) & (x20 >= 0) & (x20 <= 1.5) & (x50 <= 3))
        pad = up & ((hi5 - lo5) <= 2.5 * atr50) & (lo5 >= e20 - atr)
        nxt_high = cd["high"].shift(-1)
        lpb = pad & (nxt_high > hi5)
        bo = nxt_high > hi5
        vol = pd.to_numeric(cd.get("volume", pd.Series(np.nan, index=cd.index)), errors="coerce")
        vavg = vol.shift(1).rolling(50, min_periods=50).mean()
        lpbv = pad.shift(1, fill_value=False) & (cd["close"] > hi5.shift(1)) & (vol >= 1.5 * vavg)
    flags = {
        "LP-U": first_of_run(lpu.fillna(False)),
        "LP-B": lpb.fillna(False).to_numpy(bool),        # spaced later, on watchlist days
        "LP-BV": lpbv.fillna(False).to_numpy(bool),
        "BO": bo.fillna(False).to_numpy(bool),
        "LP": cd["new_launch_pad"].to_numpy(bool),
    }
    stop = {k: lo5.to_numpy(float) for k in DESIGNS}
    stop["LP-BV"] = lo5.shift(1).to_numpy(float)          # the pad's low (pad ended yesterday)
    buy_stop = hi5.to_numpy(float)
    return flags, stop, buy_stop, dict(o=o, h=h, l=l, c=c, e10=e10.to_numpy(float))


def run_exits(p, j, e, s):
    """Trade entered on bar j at price e with stop s. Returns {plan: (pct, R, days, done)}."""
    o, h, l, c, e10 = p["o"], p["h"], p["l"], p["c"], p["e10"]
    n = len(c)
    R = e - s
    out = {}
    # A: stop, else close on day 20
    px, days, done = np.nan, np.nan, False
    for k in range(j, min(j + HOLD_A, n)):
        if l[k] < s:
            px, days, done = (s if k == j else min(o[k], s)), k - j + 1, True
            break
    else:
        if j + HOLD_A - 1 < n:
            px, days, done = c[j + HOLD_A - 1], HOLD_A, True
    out["A"] = (px, days, done)
    # B: stop until +1R, then also close < EMA10; max 60
    px, days, done, armed = np.nan, np.nan, False, False
    for k in range(j, min(j + MAX_HOLD, n)):
        if l[k] < s:
            px, days, done = (s if k == j else min(o[k], s)), k - j + 1, True
            break
        if armed and c[k] < e10[k]:
            px, days, done = c[k], k - j + 1, True
            break
        armed = armed or h[k] >= e + R
    else:
        if j + MAX_HOLD - 1 < n:
            px, days, done = c[j + MAX_HOLD - 1], MAX_HOLD, True
    out["B"] = (px, days, done)
    # C: first close below EMA10; max 60
    px, days, done = np.nan, np.nan, False
    for k in range(j, min(j + MAX_HOLD, n)):
        if c[k] < e10[k]:
            px, days, done = c[k], k - j + 1, True
            break
    else:
        if j + MAX_HOLD - 1 < n:
            px, days, done = c[j + MAX_HOLD - 1], MAX_HOLD, True
    out["C"] = (px, days, done)
    res = {}
    for plan, (px, days, done) in out.items():
        ok = done and np.isfinite(px)
        res[f"{plan}_pct"] = (px / e - 1) * 100 if ok else np.nan
        res[f"{plan}_R"] = (px - e) / R if ok and R / e * 100 >= MIN_RISK_PCT else np.nan
        res[f"{plan}_days"] = days if ok else np.nan
    return res


def ticker_rows(cd, ticker, first_day, last_day=None):
    flags, stop, buy_stop, p = signals(cd)
    n = len(cd)
    dates = cd["date"]
    in_range = (dates >= first_day) & ((dates <= last_day) if last_day is not None else True)
    q = cd["qualified"].to_numpy(bool) & np.asarray(in_range, dtype=bool)
    rows = []
    for d in DESIGNS:
        f = flags[d] & q
        if d in ("LP-B", "LP-BV", "BO"):
            f = spaced(f)
        for i in np.flatnonzero(f):
            j = i + 1
            if j >= n or not np.isfinite(p["o"][j]) or p["o"][j] <= 0:
                continue
            if d in ("LP-B", "BO"):
                e = max(p["o"][j], buy_stop[i])
            else:
                e = p["o"][j]
            s = stop[d][i]
            if not np.isfinite(s) or s >= e:
                continue                     # opened at or below the stop: no trade
            r = {"design": d, "date": dates.iat[i].date(), "ticker": ticker, "entry": e,
                 "risk_pct": (e - s) / e * 100}
            r.update(run_exits(p, j, e, s))
            rows.append(r)
    return rows


def compute_trades(df, first_day, last_day=None, rows_fn=None):
    rows_fn = rows_fn or ticker_rows
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in ["close", "high", "low", "open", "rs_rating", "rs_rating_3m", "volume", "rs_change_20d_pct"]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    bench = (df[df["ticker"] == C.RS_LINE_BENCHMARK][["date", "close"]]
             .drop_duplicates("date").set_index("date")["close"].sort_index())
    first_day = pd.Timestamp(first_day)
    rs_col = "rs_rating_3m" if C.RS_HORIZON == "3m" else "rs_rating"
    rows, wl_days = [], 0
    for ticker, data in df.groupby("ticker", sort=True):
        win = (data["date"] >= first_day) & ((data["date"] <= last_day) if last_day is not None else True)
        if (ticker == C.RS_LINE_BENCHMARK or len(data) < 60 or (data["sector"] == "Index").any()
                or not (data.loc[win, rs_col] >= C.RS_THRESHOLD).any()):
            continue
        cd = H.series(data.sort_values("date"), bench).reset_index(drop=True)
        in_range = (cd["date"] >= first_day) & ((cd["date"] <= last_day) if last_day is not None else True)
        wl_days += int((cd["qualified"].to_numpy(bool) & np.asarray(in_range, dtype=bool)).sum())
        rows.extend(rows_fn(cd, ticker, first_day, last_day))
    return pd.DataFrame(rows), wl_days


def _f(v, d=2, suffix=""):
    return "" if v is None or not np.isfinite(v) else f"{v:.{d}f}{suffix}"


def summary_table(tr, months):
    rows = []
    for d in DESIGNS:
        g = tr[tr["design"] == d]
        for plan in PLANS:
            pct, R, days = g[f"{plan}_pct"].dropna(), g[f"{plan}_R"].dropna(), g[f"{plan}_days"].dropna()
            rows.append({
                "design": d, "exit": plan, "per month": _f(len(g) / months, 1), "trades": len(pct),
                "avg %": _f(pct.mean(), 2, "%"), "median %": _f(pct.median(), 2, "%"),
                "win": _f((pct > 0).mean() * 100 if len(pct) else np.nan, 0, "%"),
                "avg R": _f(R.mean()), "median R": _f(R.median()),
                "worse than −1R": _f((R < -1.0001).mean() * 100 if len(R) else np.nan, 0, "%"),
                "best 10% R": _f(R.quantile(0.9) if len(R) else np.nan),
                "avg days": _f(days.mean(), 1), "risk %": _f(g["risk_pct"].median(), 1, "%"),
            })
    return pd.DataFrame(rows)


def full_years(tr, all_dates):
    y = pd.Series(pd.to_datetime(pd.Series(sorted(all_dates)))).dt.year
    counts = y.value_counts()
    return sorted(int(yr) for yr, n in counts.items() if n >= MIN_YEAR_DAYS)


def year_pivot(tr, plan, years):
    y = pd.to_datetime(tr["date"]).dt.year
    rows = []
    for yr in years:
        r = {"year": yr}
        for d in DESIGNS:
            g = tr[(y == yr) & (tr["design"] == d)][f"{plan}_R"].dropna()
            r[d] = f"{_f(g.mean())} ({len(g)})" if len(g) else ""
        rows.append(r)
    return pd.DataFrame(rows)


def year_pct_pivot(tr, plan, years):
    y = pd.to_datetime(tr["date"]).dt.year
    rows = []
    for yr in years:
        r = {"year": yr}
        for d in DESIGNS:
            g = tr[(y == yr) & (tr["design"] == d)][f"{plan}_pct"].dropna()
            r[d] = _f(g.mean(), 2, "%") if len(g) else ""
        rows.append(r)
    return pd.DataFrame(rows)


def verdict_table(tr, years, months, plan="B", min_n=20):
    y = pd.to_datetime(tr["date"]).dt.year

    def avg(d, yr):
        g = tr[(y == yr) & (tr["design"] == d)][f"{plan}_R"].dropna()
        return g.mean() if len(g) >= min_n else np.nan

    lp = {yr: avg("LP", yr) for yr in years}
    bo = {yr: avg("BO", yr) for yr in years}
    rows = []
    for d in DESIGNS:
        mine = {yr: avg(d, yr) for yr in years}
        ok = [yr for yr in years if np.isfinite(mine[yr])]
        b_lp = [yr for yr in ok if np.isfinite(lp[yr]) and mine[yr] > lp[yr]]
        b_bo = [yr for yr in ok if np.isfinite(bo[yr]) and mine[yr] > bo[yr]]
        both = sorted(set(b_lp) & set(b_bo))
        rows.append({
            "design": d, "years": len(ok),
            "beat LP": "" if d == "LP" else len(b_lp),
            "beat BO": "" if d == "BO" else len(b_bo),
            "beat both": "" if d in ("LP", "BO") else f"{len(both)} ({', '.join(map(str, both))})",
            "per month": _f((tr["design"] == d).sum() / months, 1),
            "worst year R": _f(min((mine[yr] for yr in ok), default=np.nan)),
            "avg R over years": _f(np.mean([mine[yr] for yr in ok]) if ok else np.nan),
        })
    return pd.DataFrame(rows)


def main(argv):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    years = float(argv[0]) if argv and str(argv[0]).strip() else 5.0
    if not 1 <= years <= 25:
        raise SystemExit(f"years must be between 1 and 25, got {years}")
    last_day = pd.Timestamp(argv[1]) if len(argv) > 1 and str(argv[1]).strip() else None
    if last_day is not None:
        today = last_day.normalize()
    first_day = (today - pd.DateOffset(months=int(round(years * 12)))).normalize()
    q_start = first_day - pd.Timedelta(days=H.WARMUP_DAYS)
    q_end = today + pd.Timedelta(days=100) if last_day is not None else today   # room for 60-day exits
    df = client.query(W.query_sql(f"{q_start:%Y-%m-%d}", f"{q_end:%Y-%m-%d}")).to_dataframe()
    n_price_rows = len(df)
    all_dates = set(pd.to_datetime(df["date"]).dt.date)
    all_dates = {d for d in all_dates if first_day.date() <= d <= today.date()}
    tr, wl_days = compute_trades(df, first_day, last_day)
    del df
    if tr.empty:
        rep.section("LP design study", ["No trades found."])
        rep.write()
        return 0
    months = max(len(all_dates) / 21.0, 1.0)
    yrs = full_years(tr, all_dates)
    rep.section("LP design study", [
        f"Signals {first_day.date()} → {today.date()} ({years:g} years, {len(all_dates):,} trading days, "
        f"{wl_days:,} watchlist stock-days, {tr['ticker'].nunique():,} stocks; "
        f"{n_price_rows:,} price rows incl. warm-up).",
        f"Full years counted: {', '.join(map(str, yrs))} (stub years with < {MIN_YEAR_DAYS} days left out).",
        "Every design uses the 5-day low as its initial stop; 1R = entry − that stop. Exit A = hold 20 "
        "days; B = stop until +1R, then also a close below EMA10, max 60 days; C = close below EMA10 only, "
        "max 60 days. Trades whose exit isn't known yet (last ~3 months of today's runs) are left out.",
        f"Pass bar (fixed in advance): with exit B, beat both LP and BO in ≥ {PASS_YEARS} of the 11 years "
        "2016–2026 (both runs together), with ≥ 10 signals a month.",
        "Older years mostly hold stocks that still exist today (survivorship): compare designs with each other.",
    ])
    rep.table("Verdict inputs, exit B: years each design beat the current LP and the plain breakout (≥20 trades)",
              verdict_table(tr, yrs, months, "B"))
    rep.table("Year by year, exit B: avg trade R (trades)", year_pivot(tr, "B", yrs), max_rows=100)
    rep.table("Year by year, exit B: avg return %", year_pct_pivot(tr, "B", yrs), max_rows=100)
    rep.table("Year by year, exit A (hold 20 days): avg trade R (trades)", year_pivot(tr, "A", yrs), max_rows=100)
    rep.table("Year by year, exit C (EMA10 only): avg trade R (trades)", year_pivot(tr, "C", yrs), max_rows=100)
    rep.table("Whole period, every design × exit plan", summary_table(tr, months), max_rows=100)
    rep.table("Exit A vs B vs C, years each plan was best for each design (avg R)",
              plan_wins(tr, yrs))
    rep.write()
    return 0


def plan_wins(tr, years, min_n=20):
    y = pd.to_datetime(tr["date"]).dt.year
    rows = []
    for d in DESIGNS:
        wins = {p: 0 for p in PLANS}
        for yr in years:
            g = tr[(y == yr) & (tr["design"] == d)]
            vals = {p: g[f"{p}_R"].dropna() for p in PLANS}
            vals = {p: v.mean() for p, v in vals.items() if len(v) >= min_n}
            if vals:
                wins[max(vals, key=vals.get)] += 1
        rows.append({"design": d, **{f"{p} best (years)": wins[p] for p in PLANS}})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
