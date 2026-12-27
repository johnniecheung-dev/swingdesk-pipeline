"""Read-only backtest: the owner's NEW Launch Pad rule against the live LP and a plain breakout.

  python -m pipeline.lp_new [YEARS] [END]     YEARS of signals (default 5); END = last signal day
                                              (blank = today). Nothing is written anywhere.

Everything below was fixed BEFORE the test was run (agreed with the owner 2026-12-27).

NEW, on a watchlist day (history.series 'qualified'), signal at the close, buy the next open.
"SMA50 line" / "ATR% line" = the dotted 5-day averages of ×ATR-from-SMA50 and of ATR% on the page.
  1. SMA50 line: over the last 15 days it peaked, then dipped ≥ 0.5×, and is now up 2 days in a row
  2. SMA50 line is above 0 and ≤ 2.5×
  3. ATR% line: over the last 15 days it rose ≥ 0.1 points, peaked, is ≥ 0.1 below that peak, and is
     now down 2 days in a row
  4. ×ATR from EMA20 is above 0 and ≤ 1
  5. the day's red body is smaller than 0.5 × ATR
  6. the day didn't open ≥ 1 × ATR above the previous close
  The first day of each run counts (a day blocked by 5 or 6 can still be followed by a signal).
LP   the live rule, buy the next open.
BO   yardstick: buy-stop at the 5-day high on any watchlist day, one entry every 10 bars per stock.

Trades are the same for all three (lp_design.run_exits): stop = lowest low of the 5 days up to the
signal day; 1R = entry − stop; exit B = that stop until the high reaches +1R, from the next day also a
close below EMA10, max 60 days. No trade if the entry is at or below the stop.

Pass bar: with exit B, higher average R than BOTH LP and BO in ≥ 7 of the 11 years 2016–2026 (two runs
together; a year with < 20 trades of any of the three isn't a win), and ≥ 10 NEW signals a month.
For information only, no part in the pass bar: look-back 10 and 20 days, EMA20 limit 1.5, a big red
candle in the 5 days before the signal, and the distance to the stop.
"""
import sys

import numpy as np
import pandas as pd

from . import config as C
from . import history as H
from . import lp_design as D
from . import watchlist as W
from .report import Report

MAIN = ["NEW", "LP", "BO"]
VARIANTS = {"NEW": (15, 1.0), "NEW 10 days": (10, 1.0), "NEW 20 days": (20, 1.0), "NEW EMA20 ≤1.5": (15, 1.5)}
DESIGNS = MAIN + [v for v in VARIANTS if v != "NEW"]
MIN_DIP = 0.5
MAX_X50 = 2.5
MIN_ATRP_MOVE = 0.1
MAX_RED_BODY = 0.5
MAX_GAP_UP = 1.0
BIG_RED = 0.75               # information only
MIN_N = 20                   # trades a year needs before it can count
PASS_YEARS = 7


def new_lp(cd, look=15, max_x20=1.0):
    """Bool per bar: every NEW condition holds (not yet only the first day of a run)."""
    c, o = cd["close"].to_numpy(float), cd["open"].to_numpy(float)
    atr = cd["ATR"].replace(0, np.nan).to_numpy(float)
    a = pd.Series(np.asarray(cd["SMA50_ATR_Multiple"], dtype=float)).rolling(5).mean().to_numpy()
    p = pd.Series(np.asarray(cd["ATR_PCT"], dtype=float)).rolling(5).mean().to_numpy()
    n = len(c)
    out = np.zeros(n, dtype=bool)
    if n <= look + 4:
        return out
    prev = lambda x, k: np.concatenate([np.full(k, np.nan), x[:-k]])                     # noqa: E731
    with np.errstate(invalid="ignore", divide="ignore"):
        x20 = (c - cd["EMA20"].to_numpy(float)) / atr
        cheap = (cd["qualified"].to_numpy(bool)
                 & (a > prev(a, 1)) & (prev(a, 1) > prev(a, 2)) & (a > 0) & (a <= MAX_X50)
                 & (p < prev(p, 1)) & (prev(p, 1) < prev(p, 2))
                 & (x20 > 0) & (x20 <= max_x20)
                 & ((o - c) / atr < MAX_RED_BODY) & ((o - prev(c, 1)) / atr < MAX_GAP_UP))
    for i in np.flatnonzero(cheap):
        if i < look + 4:
            continue
        w, q = a[i - look:i + 1], p[i - look:i + 1]
        if np.isnan(w).any() or np.isnan(q).any():
            continue
        k = int(np.argmax(w))
        j = k + int(np.argmin(w[k:]))
        m = int(np.argmax(q))
        out[i] = (0 < k < j < look and w[k] - w[j] >= MIN_DIP
                  and 0 < m < look and q[m] - q[:m + 1].min() >= MIN_ATRP_MOVE and q[m] - q[-1] >= MIN_ATRP_MOVE)
    return out


def ticker_rows(cd, ticker, first_day, last_day=None):
    o, h, l, c = (cd[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    p = dict(o=o, h=h, l=l, c=c, e10=cd["EMA10"].to_numpy(float))
    n, dates = len(cd), cd["date"]
    in_range = (dates >= first_day) & ((dates <= last_day) if last_day is not None else True)
    q = cd["qualified"].to_numpy(bool) & np.asarray(in_range, dtype=bool)
    hi5 = cd["high"].rolling(D.PAD_N, min_periods=D.PAD_N).max().to_numpy(float)
    lo5 = cd["low"].rolling(D.PAD_N, min_periods=D.PAD_N).min().to_numpy(float)
    with np.errstate(invalid="ignore", divide="ignore"):
        red = pd.Series((o - c) / cd["ATR"].replace(0, np.nan).to_numpy(float))
        big_red = (red.shift(1).rolling(5, min_periods=1).max() >= BIG_RED).to_numpy(bool)
        flags = {d: D.first_of_run(new_lp(cd, *v)) & q for d, v in VARIANTS.items()}
        flags["LP"] = cd["new_launch_pad"].to_numpy(bool) & q
        flags["BO"] = D.spaced((np.append(h[1:], np.nan) > hi5) & q)
    rows = []
    for d in DESIGNS:
        for i in np.flatnonzero(flags[d]):
            j = i + 1
            if j >= n or not np.isfinite(o[j]) or o[j] <= 0:
                continue
            e, s = (max(o[j], hi5[i]) if d == "BO" else o[j]), lo5[i]
            if not np.isfinite(s) or s >= e:
                continue                     # opened at or below the stop: no trade
            r = {"design": d, "date": dates.iat[i].date(), "ticker": ticker, "entry": e,
                 "risk_pct": (e - s) / e * 100, "big_red": bool(big_red[i])}
            r.update(D.run_exits(p, j, e, s))
            rows.append(r)
    return rows


def _stats(g):
    R, pct = g["B_R"].dropna(), g["B_pct"].dropna()
    return {"trades": len(R), "avg R": D._f(R.mean()), "median R": D._f(R.median()), "avg %": D._f(pct.mean(), 2, "%"),
            "win": D._f((pct > 0).mean() * 100 if len(pct) else np.nan, 0, "%"),
            "avg days": D._f(g["B_days"].mean(), 1), "stop distance": D._f(g["risk_pct"].median(), 1, "%")}


def year_table(tr, years, designs, need=()):
    """One row a year: avg R (trades) per design; with `need`, whether NEW beat all of those."""
    y = pd.to_datetime(tr["date"]).dt.year
    rows = []
    for yr in years:
        R = {d: tr[(y == yr) & (tr["design"] == d)]["B_R"].dropna() for d in designs}
        r = {"year": yr, **{d: f"{D._f(v.mean())} ({len(v)})" if len(v) else "" for d, v in R.items()}}
        if need:
            enough = all(len(R[d]) >= MIN_N for d in ("NEW", *need))
            r["NEW beat both"] = ("yes" if all(R["NEW"].mean() > R[d].mean() for d in need) else "no") \
                if enough else "no (too few trades)"
        rows.append(r)
    return pd.DataFrame(rows)


def group_table(tr, designs, groups):
    rows = []
    for d in designs:
        g = tr[tr["design"] == d]
        for name, mask in groups:
            rows.append({"design": d, "group": name, **_stats(g[mask(g)])})
    return pd.DataFrame(rows)


RED_GROUPS = [("big red candle in the 5 days before", lambda g: g["big_red"]),
              ("no big red candle", lambda g: ~g["big_red"])]
RISK_GROUPS = [("stop closer than 3%", lambda g: g["risk_pct"] < 3),
               ("3% to 6%", lambda g: (g["risk_pct"] >= 3) & (g["risk_pct"] < 6)),
               ("6% to 10%", lambda g: (g["risk_pct"] >= 6) & (g["risk_pct"] < 10)),
               ("10% or more", lambda g: g["risk_pct"] >= 10)]


def main(argv):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    years = float(argv[0]) if argv and str(argv[0]).strip() else 5.0
    if not 1 <= years <= 25:
        raise SystemExit(f"years must be between 1 and 25, got {years}")
    last_day = pd.Timestamp(argv[1]).normalize() if len(argv) > 1 and str(argv[1]).strip() else None
    today = last_day if last_day is not None else pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    first_day = (today - pd.DateOffset(months=int(round(years * 12)))).normalize()
    q_start = first_day - pd.Timedelta(days=H.WARMUP_DAYS)
    q_end = today + pd.Timedelta(days=100) if last_day is not None else today   # room for 60-day exits
    df = client.query(W.query_sql(f"{q_start:%Y-%m-%d}", f"{q_end:%Y-%m-%d}")).to_dataframe()
    all_dates = {d for d in set(pd.to_datetime(df["date"]).dt.date) if first_day.date() <= d <= today.date()}
    tr, wl_days = D.compute_trades(df, first_day, last_day, rows_fn=ticker_rows)
    del df
    if tr.empty:
        rep.section("New LP backtest", ["No trades found."])
        rep.write()
        return 0
    months = max(len(all_dates) / 21.0, 1.0)
    yrs = D.full_years(tr, all_dates)
    main_years = year_table(tr, yrs, MAIN, need=("LP", "BO"))
    wins = int((main_years["NEW beat both"] == "yes").sum()) if len(main_years) else 0
    per_month = (tr["design"] == "NEW").sum() / months
    rep.section("New LP backtest", [
        f"Signals {first_day.date()} → {today.date()} ({len(all_dates):,} trading days, {wl_days:,} watchlist "
        f"stock-days, {tr['ticker'].nunique():,} stocks). Full years: {', '.join(map(str, yrs))}.",
        f"**This run: NEW beat both LP and BO in {wins} of {len(yrs)} years, {per_month:.1f} NEW trades a month.** "
        f"Pass bar, fixed in advance: {PASS_YEARS} of the 11 years 2016–2026 (add the two runs) and ≥ 10 a month.",
        "R = result ÷ the amount risked (entry to the 5-day low). Exit: that stop; after +1R also a close below "
        "EMA10; max 60 days. Trades still open at the end of the data are left out.",
        "2024–2026 charts were looked at while the rule was designed: trust 2016–2023 more. Delisted stocks are "
        "missing, so every number looks better than real life: compare the columns with each other.",
    ])
    rep.table("Year by year: avg R per trade (trades)", main_years, max_rows=100)
    rep.table("Whole period", pd.DataFrame([
        {"design": d, "per month": D._f((tr["design"] == d).sum() / months, 1), **_stats(tr[tr["design"] == d])}
        for d in MAIN]), max_rows=100)
    rep.table("For information: other settings, year by year, avg R (trades)",
              year_table(tr, yrs, list(VARIANTS)), max_rows=100)
    rep.table(f"For information: a red body ≥ {BIG_RED} × ATR in the 5 days before the signal",
              group_table(tr, MAIN, RED_GROUPS), max_rows=100)
    rep.table("For information: distance from the entry to the stop",
              group_table(tr, MAIN, RISK_GROUPS), max_rows=100)
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
