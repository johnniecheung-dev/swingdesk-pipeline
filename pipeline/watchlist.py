"""Step 4: Watchlist data → docs/watchlist_data.js

Same indicators, qualification rules and signals (LP, EPR, BF, PP; RLD was added later) as your
Combined Watchlist script (vectorised paths). Changes:
  - a ticker qualifies only if it has a bar on the latest date, so delisted
    stocks and tickers that failed today's download can't show stale data
  - the industry exclusion is added only when SECTOR_EXCLUSION is set, so stocks
    with no industry are no longer dropped
  - `m.date BETWEEN …` (not DATE(m.date)) so BigQuery reads only needed months
  - duplicate (ticker, date) rows are counted once, and listed in the page's data note
  - an earnings lookup that finds no upcoming date shows blank (was: a past date);
    a failed lookup also shows blank and never stops the run
  - index tickers (sector 'Index': SPY, QQQ, ^VIX) are never candidates; SPY is still
    the RS-line benchmark
  - average dollar volume must be at least DOLLAR_VOL_MIN
  - no PDF, no basket mode, no debug printouts
"""
import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout

import numpy as np
import pandas as pd

from . import config as C

RS_COL = "rs_rating_3m" if C.RS_HORIZON == "3m" else "rs_rating"
_SIG_COLS = [("new_launch_pad", "LP"), ("new_epr", "EPR"), ("new_bull_flag", "BF"),
             ("new_pocket_pivot", "PP"), ("new_reload", "RLD")]


def query_sql(start, end):
    excl = ""
    if C.SECTOR_EXCLUSION.strip():
        excl = f"AND COALESCE(cp.industry, '') NOT IN ('{C.SECTOR_EXCLUSION}')"
    return f"""
WITH base AS (
    SELECT m.ticker, m.date, m.close, m.high, m.low, m.open, m.rs_rating, m.rs_rating_3m, m.volume
    FROM `{C.PRICE_TABLE}` m
    WHERE m.date BETWEEN DATE '{start}' AND DATE '{end}'
      AND m.ticker NOT IN ('VIX')
    QUALIFY ROW_NUMBER() OVER (PARTITION BY m.ticker, m.date ORDER BY m.close) = 1
)
SELECT b.ticker, b.date, b.close, b.high, b.low, b.open, b.rs_rating, b.rs_rating_3m, b.volume,
    SAFE_DIVIDE(
        b.rs_rating - LAG(b.rs_rating, 20) OVER (PARTITION BY b.ticker ORDER BY b.date),
        LAG(b.rs_rating, 20)               OVER (PARTITION BY b.ticker ORDER BY b.date)
    ) * 100 AS rs_change_20d_pct,
    cp.company_name, cp.sector, cp.industry, cp.specialty
FROM base b
JOIN `{C.PROFILE_TABLE}` cp ON b.ticker = cp.ticker   -- only tickers in company_profile (as before)
WHERE TRUE {excl}
ORDER BY b.ticker, b.date
"""


# ── indicator helpers (unchanged logic) ──────────────────────────────────
def calc_RSI(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    return 100 - (100 / (1 + avg_gain / avg_loss))


def dollar_volume(close, volume):
    """Average close x volume over DOLLAR_VOL_DAYS. Up to a quarter of the days may be missing."""
    n = C.DOLLAR_VOL_DAYS
    return (close * volume).rolling(n, min_periods=n - n // 4).mean()


def _apply_cooldown(raw, cooldown):
    flags = np.zeros(len(raw), dtype=bool)
    raw_v = raw.fillna(False).astype(bool).values
    last_bar = -cooldown
    for i in range(len(raw_v)):
        if raw_v[i] and (i - last_bar) >= cooldown:
            flags[i] = True
            last_bar = i
    return pd.Series(flags, index=raw.index, dtype=bool)


def _lp(df):
    n = C.LP_LOOKBACK_DAYS
    c, e10, e20, e50 = df["close"], df["EMA10"], df["EMA20"], df["EMA50"]
    atr = df["ATR"].replace(0, np.nan)
    atrp = df["ATR_PCT"]
    uptrend = e50.diff() > 0 if C.LP_REQUIRE_UPTREND else pd.Series(True, index=df.index)
    roll_max_60 = c.rolling(60, min_periods=60).max()
    roll_min_60 = c.rolling(60, min_periods=60).min()
    prior_move = (roll_max_60 - roll_min_60) / roll_min_60.replace(0, np.nan) * 100
    prior_ok = prior_move >= C.LP_MIN_PRIOR_MOVE
    above_e20 = (c >= e20).astype(int)
    sum_above_n = above_e20.rolling(n, min_periods=n).sum()
    last_above = c >= e20
    dist_atr_bar = (c - e20).abs() / atr
    max_dist_n = dist_atr_bar.rolling(n, min_periods=n).max()
    price_ok = (sum_above_n >= n - 1) & last_above & (max_dist_n <= C.LP_ATR_DIST_EMA20_MAX)
    atr_mean_20 = atrp.rolling(20, min_periods=5).mean().shift(1)
    compressed = (atrp <= atr_mean_20 * C.LP_ATR_RELATIVE_MAX).astype(int)
    comp_base = compressed.shift(1).rolling(n - 1, min_periods=n - 1).sum()
    atr_ok = comp_base >= (n - 2)
    spread_pct = (e10 - e20).abs() / c.replace(0, np.nan) * 100
    spread_sum = (spread_pct <= C.LP_EMA_SPREAD_MAX).astype(int).rolling(n, min_periods=n).sum()
    spread_ok = spread_sum >= (n - 1)
    return (uptrend & prior_ok & price_ok & atr_ok & spread_ok).fillna(False).astype(bool)


def _lp_new(df):
    """LP mark: first day of a Launch Pad run, only if that day's ATR% is in range.
    A run that starts outside the range gets no mark later."""
    lp = df["launch_pad"]
    return lp & ~lp.shift(1, fill_value=False) & df["ATR_PCT"].between(C.LP_ATR_PCT_MIN, C.LP_ATR_PCT_MAX)


def _epr(df):
    c, o, e10, e20, e50, rsi = df["close"], df["open"], df["EMA10"], df["EMA20"], df["EMA50"], df["RSI"]
    ema50_rising = e50 > e50.shift(C.EPR_EMA50_SLOPE_BARS)
    fan_ok = e10 > e20
    reclaimed = c >= e20
    rsi_up = rsi > rsi.shift(1)
    near_mult = 1.0 + C.EPR_EMA20_NEAR_PCT / 100
    dip_1 = (rsi.shift(1) < C.EPR_RSI_DIP_THRESHOLD) & (c.shift(1) <= e20.shift(1) * near_mult)
    dip_2 = (rsi.shift(2) < C.EPR_RSI_DIP_THRESHOLD) & (c.shift(2) <= e20.shift(2) * near_mult)
    dip_ok = dip_1 | dip_2

    def _crash(k):
        o_s, c_s, c_prev = o.shift(k), c.shift(k), c.shift(k + 1)
        body_pct = (o_s - c_s) / o_s.replace(0, np.nan) * 100
        ctoc_pct = (c_prev - c_s) / c_prev.replace(0, np.nan) * 100
        worst = np.maximum(body_pct.fillna(0), ctoc_pct.fillna(0))
        return (o_s > c_s) & (worst >= C.EPR_MAX_RED_BAR_DROP)

    no_crash = ~(_crash(1) | _crash(2))
    raw = ema50_rising & fan_ok & reclaimed & rsi_up & dip_ok & no_crash
    return _apply_cooldown(raw, C.EPR_COOLDOWN_BARS)


def _bf(df):
    c, l, rsi = df["close"], df["low"], df["RSI"]
    s50a, e10, e20, dist = df["SMA50_ATR_Multiple"], df["EMA10"], df["EMA20"], df["Dist_SMA200_pct"]
    parabolic = ((s50a >= C.BF_PARABOLIC_ATR_MIN) & (rsi >= C.BF_PARABOLIC_RSI_MIN)
                 & (dist >= C.BF_PARABOLIC_DIST_MIN))
    had_parabolic = (parabolic.astype(float).shift(1)
                     .rolling(C.BF_LOOKBACK_BARS, min_periods=1).max().fillna(0).astype(bool))
    dip_yesterday = l.shift(1) <= e20.shift(1) * (1 + C.BF_EMA20_NEAR_PCT / 100)
    raw = had_parabolic & dip_yesterday & (c >= e10) & (rsi > rsi.shift(1))
    raw.iloc[:C.BF_LOOKBACK_BARS + 5] = False
    return _apply_cooldown(raw, C.BF_COOLDOWN_BARS)


def _pp(df):
    c, h, l, vol = df["close"], df["high"], df["low"], df["volume"]
    e20, e50, e200 = df["EMA20"], df["EMA50"], df["EMA200"]
    atr = df["ATR"].replace(0, np.nan)
    s50a = df["SMA50_ATR_Multiple"]
    uptrend = ((e50.diff() > 0) & (c >= e200)) if C.PP_REQUIRE_UPTREND else pd.Series(True, index=df.index)
    up_day = c > c.shift(1)
    down_vol = vol.where(c < c.shift(1), other=0.0)
    max_down_vol = down_vol.rolling(C.PP_DOWN_VOL_LOOKBACK, min_periods=1).max().shift(1)
    vol_surge = vol > max_down_vol
    near_ema20 = (c - e20).abs() / atr <= C.PP_EMA20_ATR_DIST
    roll_high_50 = h.rolling(51, min_periods=1).max()
    near_high = (roll_high_50 - c) / roll_high_50.replace(0, np.nan) * 100 <= C.PP_NEAR_HIGH_PCT
    upper_half = c >= l + 0.5 * (h - l)
    not_ext = s50a < C.PP_MAX_ATR_EXTENSION
    raw = uptrend & up_day & vol_surge & near_ema20 & near_high & upper_half & not_ext
    raw.iloc[:max(C.PP_DOWN_VOL_LOOKBACK + 1, 50)] = False
    return _apply_cooldown(raw, C.PP_COOLDOWN_BARS)


def _reload(df):
    """Reload: the stock was stretched above EMA20, cooled off and is turning up again.
    True on the first day of a run only, and only if the RS rating passes on that day."""
    c, atr = df["close"], df["ATR"].replace(0, np.nan)
    x20, x50 = (c - df["EMA20"]) / atr, df["SMA50_ATR_Multiple"]
    a20, a50 = x20.rolling(5).mean(), x50.rolling(5).mean()

    def _dip(w):                       # top of the window minus the lowest point after it
        k = int(np.argmax(w))
        return w[k] - w[k:].min()

    dip = a20.rolling(C.RLD_LOOKBACK_BARS + 1).apply(_dip, raw=True)
    rising = lambda s: (s > s.shift(1)) & (s.shift(1) > s.shift(2))
    on = ((c > df["SMA50"]) & (c >= df["SMA200"])
          & df["ATR_PCT"].between(C.RLD_ATR_PCT_MIN, C.RLD_ATR_PCT_MAX)
          & (x20 > 0) & (x20 <= C.RLD_MAX_ATR_EMA20) & (x50 >= C.RLD_MIN_ATR_SMA50)
          & (dip >= C.RLD_MIN_DIP) & rising(a20) & rising(a50) & (x20 >= a20) & (x50 >= a50))
    return on & ~on.shift(1, fill_value=False) & (df[RS_COL] >= C.RS_THRESHOLD)


def _last_notnull(s, default=""):
    s = s.dropna()
    return s.iloc[-1] if len(s) else default


def compute(df):
    """df: the query result. Returns (check_date, summary_rows, charts)."""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in ["close", "high", "low", "open", "rs_rating", "rs_rating_3m", "volume", "rs_change_20d_pct"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    for col in ["company_name", "sector", "industry", "specialty"]:
        df[col] = df.groupby("ticker")[col].transform(lambda x: x.ffill().bfill())

    bench = (df[df["ticker"] == C.RS_LINE_BENCHMARK][["date", "close"]]
             .drop_duplicates("date").set_index("date")["close"].sort_index())
    if bench.empty:
        raise RuntimeError(f"Benchmark {C.RS_LINE_BENCHMARK} not found in the watchlist query")

    check_date = df["date"].max()
    compute_start = check_date - pd.DateOffset(months=C.WL_COMPUTE_MONTHS)
    display_start = check_date - pd.DateOffset(months=C.WL_DISPLAY_MONTHS)
    rows, charts = [], {}

    for ticker, data in df.groupby("ticker"):
        if ticker == C.RS_LINE_BENCHMARK or (data["sector"] == "Index").any():   # SPY, QQQ, ^VIX
            continue
        data = data.sort_values("date").copy()
        if data["date"].iloc[-1] != check_date:        # no bar today: stale or delisted
            continue
        data["EMA10"] = data["close"].ewm(span=10, adjust=False).mean()
        data["EMA20"] = data["close"].ewm(span=20, adjust=False).mean()
        data["EMA50"] = data["close"].ewm(span=50, adjust=False).mean()
        data["EMA200"] = data["close"].ewm(span=200, adjust=False).mean()
        data["SMA50"] = data["close"].rolling(50).mean()
        data["SMA200"] = data["close"].rolling(200).mean()

        r = data.iloc[-1]
        if not (r[RS_COL] >= C.RS_THRESHOLD and pd.notna(r["SMA200"]) and r["close"] >= r["SMA200"]
                and pd.notna(r["SMA50"]) and r["close"] >= r["SMA50"] * 1.0001):
            continue

        dollar_vol = dollar_volume(data["close"], data["volume"]).iloc[-1]
        if not dollar_vol >= C.DOLLAR_VOL_MIN:         # also when volume is missing
            continue

        cd = data[(data["date"] >= compute_start) & (data["date"] <= check_date)].copy()
        if len(cd) < 30:
            continue
        cd["TR"] = pd.concat([cd["high"] - cd["low"],
                              (cd["high"] - cd["close"].shift(1)).abs(),
                              (cd["low"] - cd["close"].shift(1)).abs()], axis=1).max(axis=1)
        cd["ATR"] = cd["TR"].rolling(window=C.ATR_PERIOD).mean()
        cd["ATR_PCT"] = cd["ATR"] / cd["close"] * 100
        cd["StopLoss"] = cd["high"].rolling(window=C.CHANDELIER_LOOKBACK).max() - C.ATR_MULTIPLIER * cd["ATR"]
        if not (cd["ATR_PCT"].iloc[-1] >= C.ATR_PCT_MIN):
            continue
        cd["RSI"] = calc_RSI(cd["close"], 14)
        cd["Dist_SMA50_pct"] = (cd["close"] - cd["SMA50"]) / cd["SMA50"] * 100
        cd["Dist_SMA200_pct"] = (cd["close"] - cd["SMA200"]) / cd["SMA200"] * 100
        cd["SMA50_ATR_Multiple"] = np.where(cd["ATR"] > 0, (cd["close"] - cd["SMA50"]) / cd["ATR"], np.nan)
        cd["bench_close"] = cd["date"].map(bench).ffill()
        cd["RS_Line"] = np.where(cd["bench_close"] > 0, cd["close"] / cd["bench_close"], np.nan)
        cd["RS_Line_EMA21"] = cd["RS_Line"].ewm(span=21, adjust=False).mean()
        above = cd["RS_Line"] > cd["RS_Line_EMA21"]
        cd["RS_Line_cross_above"] = above & ~above.shift(1, fill_value=False)

        cd["launch_pad"] = _lp(cd)
        cd["epr"] = _epr(cd)
        cd["bull_flag"] = _bf(cd)
        cd["pocket_pivot"] = _pp(cd)
        cd["new_reload"] = _reload(cd)
        cd["TrailStop"], cd["trail_exit"], cd["trail_new"] = ema10_stop(cd)
        cd["GuideStop"], cd["guide_exit"], cd["guide_new"] = guide_stop(
            cd, _lp_new(cd) | cd["new_reload"] | cd["epr"] | cd["bull_flag"] | cd["pocket_pivot"])
        p25m = cd["SMA50_ATR_Multiple"].rolling(C.SWEETSPOT_LOOKBACK, min_periods=20).quantile(0.25)
        p25a = cd["ATR_PCT"].rolling(C.SWEETSPOT_LOOKBACK, min_periods=20).quantile(0.25)
        cd["sweet_spot"] = (cd["SMA50_ATR_Multiple"] <= p25m) & (cd["ATR_PCT"] <= p25a)

        pdf = cd[cd["date"] >= display_start].copy().reset_index(drop=True)
        if pdf.empty:
            continue
        pdf["RS_Line_new_high"] = pdf["RS_Line"] >= pdf["RS_Line"].expanding().max().shift(1)
        price_new_high = pdf["close"] >= pdf["close"].expanding().max().shift(1)
        price_recent = price_new_high.astype(float).rolling(5, min_periods=1).max().astype(bool)
        pdf["RS_Line_leads_price"] = pdf["RS_Line_new_high"] & ~price_recent
        pdf["new_launch_pad"] = _lp_new(pdf)
        pdf["new_epr"] = pdf["epr"]
        pdf["new_bull_flag"] = pdf["bull_flag"]
        pdf["new_pocket_pivot"] = pdf["pocket_pivot"]

        last = pdf.iloc[-1]
        rsi_last = pdf["RSI"].ffill().iloc[-1]
        rs_chg = pdf["rs_change_20d_pct"].ffill().iloc[-1]
        recent5, last1 = pdf.tail(5), pdf.tail(1)
        sigs = [lbl for col, lbl in _SIG_COLS if recent5[col].any()]
        sigs_today = [lbl for col, lbl in _SIG_COLS if last1[col].any()]
        rnd = lambda v, d: round(float(v), d) if pd.notna(v) else None
        rows.append({
            "Ticker": ticker, "Date": last["date"].strftime("%Y-%m-%d"),
            "Open": rnd(last["open"], 2), "Close": rnd(last["close"], 2),
            "Low": rnd(last["low"], 2), "High": rnd(last["high"], 2),
            "EMA10": rnd(last["EMA10"], 2), "EMA20": rnd(last["EMA20"], 2),
            "SMA50": rnd(last["SMA50"], 2), "SMA200": rnd(last["SMA200"], 2),
            "ATR-SMA50": rnd(last["SMA50_ATR_Multiple"], 2),
            "Signal": "+".join(sigs) or None,
            "RSI": rnd(rsi_last, 1), "ATR14_pct": rnd(last["ATR_PCT"], 2),
            "RS": rnd(last[RS_COL], 1), "RS20dpct": rnd(rs_chg, 1),
            "Signal_today": "+".join(sigs_today) or None,
            "Company": _last_notnull(data["company_name"]) or None,
            "Sector": _last_notnull(data["sector"]) or None,
            "Industry": _last_notnull(data["industry"]) or None,
            "Specialty": _last_notnull(data["specialty"]) or None,
            "Earnings": None, "DollarVol": int(round(dollar_vol)),
        })
        charts[ticker] = _chart(pdf)

    return check_date, rows, charts


def _sig5(v):
    if v is None or not pd.notna(v) or not np.isfinite(v):
        return None
    return float(f"{float(v):.5g}")


def _idx(s):
    return [int(i) for i in np.flatnonzero(s.fillna(False).astype(bool).values)]


def _follow(o, c, e10, b, line, out, busy=None):
    """Write the EMA10 stop of a trade bought at the open of day b into line / out.
    Returns the sell day, the first day `busy` is set, or len(c) when the trade is still open."""
    normal, big = 1 - C.STOP_EMA10_PCT / 100, 1 - C.STOP_EMA10_BIG_PCT / 100
    top, was_big, below = e10[b], False, 0
    line[b] = top * normal
    for j in range(b + 1, len(c)):
        if busy is not None and busy[j]:
            return j
        top = max(top, e10[j])
        is_big = c[j] >= o[b] * (1 + C.STOP_BIG_GAIN_PCT / 100)
        was_big |= is_big
        line[j] = max(line[j - 1], top * (big if is_big else normal))     # never moves down
        below = below + 1 if c[j] < line[j] else 0
        if below >= C.STOP_CONFIRM_DAYS or (was_big and c[j] < line[j] * (1 - C.STOP_CRASH_PCT / 100)):
            out[j] = True
            return j
    return len(c)


def ema10_stop(df):
    """EMA_PCT exit for LP and RLD trades, one trade at a time. Buy at the open after the signal; from the next day on,
    2 closes in a row below the line (or one crash through it after a big gain) mean sell at the next open.
    The line never moves down; Script 2B lets it drop when the gain falls back under 20%.
    Signals only count on days the stock passes the RS and trend rules. Breadth and earnings are not checked.
    Returns (line, exit, new): new = the last day has a signal that would start a trade at the next open."""
    o, c, e10 = (df[k].to_numpy(dtype=float) for k in ("open", "close", "EMA10"))
    sig = ((_lp_new(df) | df["new_reload"]) & (df[RS_COL] >= C.RS_THRESHOLD)
           & (df["close"] > df["SMA50"]) & (df["close"] >= df["SMA200"])).to_numpy(dtype=bool)
    n = len(c)
    line, out, new, i = np.full(n, np.nan), np.zeros(n, dtype=bool), False, 0
    while i < n:
        if not sig[i]:
            i += 1
            continue
        if i == n - 1:
            new = True
            break
        b = i + 1
        buy = o[b]
        if not buy >= o[i] * (1 - C.STOP_GAP_SKIP_PCT / 100):     # also when an open is missing
            i += 1
            continue
        i = _follow(o, c, e10, b, line, out)      # a new signal on the sell day can start the next trade
    return line, out, new


def guide_stop(df, marks):
    """The same line after any other mark (EPR, BF, PP, or an LP outside the rules), as a guide only: not tested as an exit.
    One at a time, and only while no LP / RLD line (TrailStop) is running. Returns (line, exit, new) like ema10_stop."""
    o, c, e10 = (df[k].to_numpy(dtype=float) for k in ("open", "close", "EMA10"))
    sig, sold = marks.to_numpy(dtype=bool), df["trail_exit"].to_numpy(dtype=bool)
    busy = df["TrailStop"].notna().to_numpy()
    n = len(c)
    line, out, new, i = np.full(n, np.nan), np.zeros(n, dtype=bool), False, 0
    while i < n:
        if not sig[i] or (busy[i] and not sold[i]):
            i += 1
        elif i == n - 1:
            new = not df["trail_new"].iloc[-1]
            break
        elif busy[i + 1] or np.isnan(o[i + 1]):
            i += 1
        else:
            i = _follow(o, c, e10, i + 1, line, out, busy)
    return line, out, bool(new)


def _chart(p):
    ser = lambda col: [_sig5(v) for v in p[col].values]
    return {
        "d": p["date"].dt.strftime("%Y-%m-%d").tolist(),
        "o": ser("open"), "h": ser("high"), "l": ser("low"), "c": ser("close"),
        "v": [int(v) if pd.notna(v) else None for v in p["volume"].values],
        "e10": ser("EMA10"), "e20": ser("EMA20"), "s50": ser("SMA50"), "s200": ser("SMA200"),
        "stop": ser("StopLoss"), "tstop": ser("TrailStop"), "atrp": ser("ATR_PCT"), "rsi": ser("RSI"),
        "atrx": ser("SMA50_ATR_Multiple"), "d50": ser("Dist_SMA50_pct"), "d200": ser("Dist_SMA200_pct"),
        "rsl": ser("RS_Line"), "rse": ser("RS_Line_EMA21"), "rsr": ser(RS_COL),
        "lp": _idx(p["new_launch_pad"]), "epr": _idx(p["new_epr"]), "bf": _idx(p["new_bull_flag"]),
        "pp": _idx(p["new_pocket_pivot"]), "rnh": _idx(p["RS_Line_new_high"]),
        "rld": _idx(p["RS_Line_leads_price"]), "rcx": _idx(p["RS_Line_cross_above"]),
        "reload": _idx(p["new_reload"]),      # the RLD signal ("rld" above is the RS line dot)
        "ss": _idx(p["sweet_spot"]), "tx": _idx(p["trail_exit"]), "tn": int(p["trail_new"].iloc[-1]),
        "g": ser("GuideStop"), "gx": _idx(p["guide_exit"]), "gn": int(p["guide_new"].iloc[-1]),
    }


# ── earnings (live Yahoo call, for signal tickers missing from upcoming_earnings) ──────────────────────
def _one_earnings(tk, today):
    import yfinance as yf
    t = yf.Ticker(tk)
    try:
        cal = t.calendar
        if cal and isinstance(cal, dict):
            future = [d for d in cal.get("Earnings Date", []) if hasattr(d, "year") and
                      (d.date() if hasattr(d, "date") and callable(d.date) else d) >= today]
            if future:
                return min(future).strftime("%Y-%m-%d")
    except Exception:
        pass
    try:
        ed = t.earnings_dates
        if ed is not None and not ed.empty:
            future = [i for i in ed.index if hasattr(i, "date") and i.date() >= today]
            if future:
                return min(future).strftime("%Y-%m-%d")
    except Exception:
        pass
    return None


def fetch_earnings(tickers, today):
    """Returns ({ticker: 'YYYY-MM-DD' or None}, [tickers whose lookup failed or timed out])."""
    out, failed = {}, []
    ex = ThreadPoolExecutor(max_workers=2)
    futs = {tk: ex.submit(_one_earnings, tk, today) for tk in tickers}
    for tk, f in futs.items():
        try:
            out[tk] = f.result(timeout=C.EARNINGS_TIMEOUT_SEC)
        except (FutTimeout, Exception):
            out[tk] = None
        if out[tk] is None:
            failed.append(tk)
    ex.shutdown(wait=False, cancel_futures=True)   # never wait on a hung lookup
    return out, failed


def to_js(check_date, rows, charts, dup_tickers):
    data = {"asof": check_date.strftime("%Y-%m-%d"),
            "criteria": {"rs": C.RS_THRESHOLD, "atr": C.ATR_PCT_MIN, "dvol": C.DOLLAR_VOL_MIN,
                         "dvolCaution": C.DOLLAR_VOL_CAUTION, "dvolDays": C.DOLLAR_VOL_DAYS},
            "rows": rows, "charts": charts,
            "dup": sorted(t for t in dup_tickers if t in charts)}
    return "window.WL=" + json.dumps(data, separators=(",", ":"), allow_nan=False) + ";\n"


def run(client, end_date, dup_tickers=(), upcoming=None, caps=None):
    """upcoming: {ticker: next earnings date} from the upcoming_earnings table, used for every row.
    Stocks with a signal today that have none there are looked up at Yahoo, as before.
    caps: {ticker: (market cap, day it is from)} from the market_cap_daily table."""
    end = pd.Timestamp(end_date)
    start = end - pd.Timedelta(days=C.WL_QUERY_DAYS)
    df = client.query(query_sql(f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}")).to_dataframe()
    check_date, rows, charts = compute(df)

    sig_tickers = [r["Ticker"] for r in rows if r["Signal_today"]]
    failed, earn = [], dict(upcoming or {})
    ask = [t for t in sig_tickers if t not in earn]
    if ask:
        found, failed = fetch_earnings(ask, pd.Timestamp.now(tz="America/New_York").date())
        earn.update(found)
    for r in rows:
        r["Earnings"] = earn.get(r["Ticker"])
        r["MarketCap"], r["MarketCapDate"] = (caps or {}).get(r["Ticker"], (None, None))
    summary = {"date": check_date.strftime("%Y-%m-%d"), "qualified": len(rows),
               "tickers": " ".join(sorted(r["Ticker"] for r in rows)),
               "signals_today": len(sig_tickers), "with_earnings_date": sum(1 for r in rows if r["Earnings"]),
               "with_market_cap": sum(1 for r in rows if r["MarketCap"]),
               "earnings_missing": failed}
    return to_js(check_date, rows, charts, dup_tickers), summary, rows
