"""Read-only: show each Launch Pad (LP) check, with its numbers, for one stock and a range of days.

  python -m pipeline.lp_explain AZTA 2026-10-20 2026-10-28

Prices are loaded over the same window the history charts use (24 months + warm-up up to
today), so EMAs and ATR match the chart's LP markers. Nothing is written to BigQuery or
the website; the tables go to the log and the run's Summary page.
"""
import sys

import numpy as np
import pandas as pd

from . import config as C
from . import history as H
from . import watchlist as W
from .report import Report


def lp_checks(cd, strings=True):
    """cd: one stock's series from history.series(). Returns every LP check with its numbers.
    Mirrors watchlist._lp line by line; explain() checks the result equals _lp."""
    n = C.LP_LOOKBACK_DAYS
    c, e10, e20, e50 = cd["close"], cd["EMA10"], cd["EMA20"], cd["EMA50"]
    atr = cd["ATR"].replace(0, np.nan)
    atrp = cd["ATR_PCT"]
    out = pd.DataFrame({"date": cd["date"].dt.date, "close": c.round(2), "ema20": e20.round(2),
                        "atr": atr.round(2), "rs": cd[W.RS_COL], "on_watchlist": cd["qualified"]})

    slope = e50.diff()
    out["1 ema50_slope"] = slope.round(3)
    out["1 ok"] = (slope > 0) if C.LP_REQUIRE_UPTREND else True

    hi, lo = c.rolling(60, min_periods=60).max(), c.rolling(60, min_periods=60).min()
    move = (hi - lo) / lo.replace(0, np.nan) * 100
    out["2 move60_%"] = move.round(1)
    out["2 ok"] = move >= C.LP_MIN_PRIOR_MOVE

    dist = (c - e20) / atr
    above5 = (c >= e20).astype(int).rolling(n, min_periods=n).sum()
    maxd5 = dist.abs().rolling(n, min_periods=n).max()
    out["3 dist_atr"] = dist.round(2)
    out[f"3 above_in_{n}"] = above5
    out["3 max|dist|"] = maxd5.round(2)
    out["3 ok"] = (above5 >= n - 1) & (c >= e20) & (maxd5 <= C.LP_ATR_DIST_EMA20_MAX)

    avg20 = atrp.rolling(20, min_periods=5).mean().shift(1)
    calm = (atrp <= avg20 * C.LP_ATR_RELATIVE_MAX).astype(int)
    calm_prev = calm.shift(1).rolling(n - 1, min_periods=n - 1).sum()
    out["4 atr%"] = atrp.round(2)
    out["4 /avg20"] = (atrp / avg20).round(2)
    out[f"4 calm_prev{n - 1}"] = calm_prev
    out["4 ok"] = calm_prev >= n - 2

    spread = (e10 - e20).abs() / c.replace(0, np.nan) * 100
    tight = (spread <= C.LP_EMA_SPREAD_MAX).astype(int).rolling(n, min_periods=n).sum()
    out["5 spread_%"] = spread.round(2)
    out[f"5 tight_in_{n}"] = tight
    out["5 ok"] = tight >= n - 1

    oks = ["1 ok", "2 ok", "3 ok", "4 ok", "5 ok"]
    out[oks] = out[oks].fillna(False).astype(bool)
    out["LP"] = out[oks].all(axis=1)
    out["new_LP"] = out["LP"] & ~out["LP"].shift(1, fill_value=False)
    if strings:
        out["failing"] = out[oks].apply(lambda r: ",".join(k[0] for k in oks if not r[k]) or "-", axis=1)
    lp2_checks(cd, out, strings)
    return out


# LP2: test version from tradingview/launch_pad_test.pine (same defaults). Not used by the pipeline.
LP2_TIGHT_DAYS = 5      # tight bars: days, today included
LP2_TIGHT_MAX = 0.75    # their average true range ≤ x × 50-day ATR
LP2_BASE_MAX = 2.0      # look-back high − low ≤ x × 50-day ATR
LP2_TODAY_DIST = 1.0    # today: close ≥ EMA20 and ≤ x ATR above it
LP2_COOLDOWN = 10       # bars between LP2 signals


def lp2_checks(cd, out, strings=True):
    """Adds LP2 columns to `out`: checks 1, 2, 3, 5 kept, check 4 replaced by T, B and D."""
    n = C.LP_LOOKBACK_DAYS
    tr, c, e20 = cd["TR"], cd["close"], cd["EMA20"]
    atr50 = tr.rolling(50, min_periods=50).mean()
    tight = tr.rolling(LP2_TIGHT_DAYS, min_periods=LP2_TIGHT_DAYS).mean() / atr50
    base = (cd["high"].rolling(n, min_periods=n).max() - cd["low"].rolling(n, min_periods=n).min()) / atr50
    dist = (c - e20) / cd["ATR"].replace(0, np.nan)
    out["T tight_bars/atr50"] = tight.round(2)
    out["T ok"] = (tight <= LP2_TIGHT_MAX).fillna(False)
    out["B base/atr50"] = base.round(2)
    out["B ok"] = (base <= LP2_BASE_MAX).fillna(False)
    out["D ok"] = ((c >= e20) & (dist <= LP2_TODAY_DIST)).fillna(False)
    oks = ["1 ok", "2 ok", "3 ok", "5 ok", "T ok", "B ok", "D ok"]
    out["LP2"] = out[oks].all(axis=1)
    if strings:
        out["LP2_failing"] = out[oks].apply(lambda r: ",".join(k[0] for k in oks if not r[k]) or "-", axis=1)
    edge = (out["LP2"] & ~out["LP2"].shift(1, fill_value=False)).values
    fired, last = np.zeros(len(edge), dtype=bool), None
    for i, e in enumerate(edge):
        if e and (LP2_COOLDOWN == 0 or last is None or i - last >= LP2_COOLDOWN):
            fired[i], last = True, i
    out["new_LP2"] = fired


def explain(df, ticker, start, end):
    """df: prices for the ticker and the benchmark (query_sql columns). Returns the rows for start..end."""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in ["close", "high", "low", "open", "rs_rating", "rs_rating_3m", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    bench = (df[df["ticker"] == C.RS_LINE_BENCHMARK][["date", "close"]]
             .drop_duplicates("date").set_index("date")["close"].sort_index())
    data = df[df["ticker"] == ticker].sort_values("date")
    if data.empty:
        raise SystemExit(f"No prices for {ticker}")
    cd = H.series(data, bench)
    t = lp_checks(cd)
    if not (t["LP"].values == W._lp(cd).values).all():
        raise RuntimeError("lp_checks disagrees with watchlist._lp; fix lp_explain.py")
    d = pd.to_datetime(t["date"])
    return t[(d >= pd.Timestamp(start)) & (d <= pd.Timestamp(end))].reset_index(drop=True)


def query_sql(ticker, start, end):
    return f"""
SELECT ticker, date, close, high, low, open, rs_rating, rs_rating_3m, volume
FROM `{C.PRICE_TABLE}`
WHERE date BETWEEN DATE '{start:%Y-%m-%d}' AND DATE '{end:%Y-%m-%d}'
  AND ticker IN ('{ticker}', '{C.RS_LINE_BENCHMARK}')
QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker, date ORDER BY close) = 1
ORDER BY ticker, date
"""


def main(argv):
    if len(argv) != 3:
        raise SystemExit("usage: python -m pipeline.lp_explain TICKER YYYY-MM-DD YYYY-MM-DD")
    ticker = argv[0].strip().upper()
    if not ticker.replace(".", "").replace("-", "").isalnum() or len(ticker) > C.MAX_TICKER_LEN:
        raise SystemExit(f"Bad ticker: {ticker!r}")
    start, end = pd.Timestamp(argv[1]), pd.Timestamp(argv[2])
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    # same window as the history charts: 24 months + warm-up before today
    q_start = (today - pd.DateOffset(months=C.WL_HISTORY_MONTHS)).normalize() - pd.Timedelta(days=H.WARMUP_DAYS)
    df = client.query(query_sql(ticker, q_start, today)).to_dataframe()
    t = explain(df, ticker, start, end)

    rep = Report()
    limits = (f"Limits: 1 EMA50 one-day slope > 0 · 2 60-day range ≥ {C.LP_MIN_PRIOR_MOVE}% · "
              f"3 close ≥ EMA20 on ≥ {C.LP_LOOKBACK_DAYS - 1} of {C.LP_LOOKBACK_DAYS} days incl. today, "
              f"and |close − EMA20| ≤ {C.LP_ATR_DIST_EMA20_MAX} ATR on all of them · "
              f"4 ATR% ≤ {C.LP_ATR_RELATIVE_MAX} × prior 20-day avg on ≥ {C.LP_LOOKBACK_DAYS - 2} "
              f"of the previous {C.LP_LOOKBACK_DAYS - 1} days · "
              f"5 |EMA10 − EMA20| ≤ {C.LP_EMA_SPREAD_MAX}% of price on ≥ {C.LP_LOOKBACK_DAYS - 1} "
              f"of {C.LP_LOOKBACK_DAYS} days")
    limits2 = (f"LP2 (test only, not used by the pipeline): checks 1, 2, 3, 5 as above; 4 replaced by "
               f"T avg true range of last {LP2_TIGHT_DAYS} days ≤ {LP2_TIGHT_MAX} × 50-day ATR · "
               f"B {C.LP_LOOKBACK_DAYS}-day high − low ≤ {LP2_BASE_MAX} × 50-day ATR · "
               f"D close ≥ EMA20 and ≤ {LP2_TODAY_DIST} ATR above it today · {LP2_COOLDOWN}-bar cool-down")
    rep.section(f"LP checks for {ticker}, {start.date()} to {end.date()}",
                [f"Prices loaded {q_start.date()} → {today.date()} (same window as the history charts).",
                 limits, limits2,
                 "`failing` / `LP2_failing` list the checks that did not pass that day."])
    summary = ["date", "close", "rs", "on_watchlist", "failing", "LP", "new_LP", "LP2_failing", "LP2", "new_LP2"]
    rep.table("Summary", t[summary])
    rep.table("1–3: trend, prior move, price vs EMA20",
              t[["date", "1 ema50_slope", "1 ok", "2 move60_%", "2 ok", "close", "ema20", "atr",
                 "3 dist_atr", f"3 above_in_{C.LP_LOOKBACK_DAYS}", "3 max|dist|", "3 ok"]])
    rep.table("4–5: volatility and EMA spread",
              t[["date", "4 atr%", "4 /avg20", f"4 calm_prev{C.LP_LOOKBACK_DAYS - 1}", "4 ok",
                 "5 spread_%", f"5 tight_in_{C.LP_LOOKBACK_DAYS}", "5 ok"]])
    rep.table("LP2 only: tight bars (T), tight base (B), close to EMA20 today (D)",
              t[["date", "T tight_bars/atr50", "T ok", "B base/atr50", "B ok", "3 dist_atr", "D ok",
                 "LP2", "new_LP2"]])
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
