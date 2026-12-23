"""Step 3: Momentum Breadth Dashboard data (v2.8 logic) → docs/data.json

Same metrics, regime rules and Top 20 as v2.8. Changes:
  fix a  Q2 (Top 20): 52-week high is blank until a ticker has NH_PERIOD rows,
         same rule as Q1, so recent IPOs no longer get a ★ or "off high"
  fix b  MA50 is blank until a ticker has MA50_PERIOD rows; % above MA50 uses only
         stocks with a valid MA50 as its denominator (as % above MA200 already did)
  fix c  computes WARMUP_DAYS more than it shows, then drops them, so the 10-day
         averages and the regime confirmation are complete on the first shown day
  fix d  stocks with no sector are shown as "Unknown" instead of being dropped
         (only tickers present in company_profile are counted, as in v2.8)
  other  tickers whose sector is 'Index' are excluded as well as the fixed list;
         duplicate (ticker, date) rows are counted once
  no PNG; the dashboard settings are written into data.json for the web page
"""
import json

import numpy as np
import pandas as pd

from . import config as C

_RATIO_DN_FLOOR = 0.5


def _exclude_sql():
    lst = ", ".join(f"'{t}'" for t in C.BREADTH_EXCLUDE)
    return f"m.ticker NOT IN ({lst}) AND COALESCE(cp.sector, '') != 'Index'"


def q1_sql(target):
    first_day = C.DISPLAY_DAYS + C.WARMUP_DAYS
    return f"""
WITH base AS (
    SELECT m.ticker, m.date, m.close, m.rs_rating,
           COALESCE(NULLIF(TRIM(cp.sector), ''), 'Unknown') AS sector
    FROM `{C.PRICE_TABLE}` m
    JOIN `{C.PROFILE_TABLE}` cp ON m.ticker = cp.ticker   -- only tickers in company_profile (as v2.8)
    WHERE m.date BETWEEN DATE_SUB(DATE '{target}', INTERVAL {C.Q1_LOOKBACK_DAYS} DAY)
                     AND DATE '{target}'
      AND {_exclude_sql()}
    QUALIFY ROW_NUMBER() OVER (PARTITION BY m.ticker, m.date ORDER BY m.close) = 1
),
windowed AS (
    SELECT ticker, date, close, rs_rating, sector,
        ROW_NUMBER() OVER w AS rn,
        SAFE_DIVIDE(close - LAG(close, 1) OVER w, LAG(close, 1) OVER w) * 100 AS ret_1d,
        SAFE_DIVIDE(close - LAG(close, 65) OVER w, LAG(close, 65) OVER w) * 100 AS ret_65d,
        SAFE_DIVIDE(close - LAG(close, 21) OVER w, LAG(close, 21) OVER w) * 100 AS ret_21d,
        SAFE_DIVIDE(close - LAG(close, 13) OVER w, LAG(close, 13) OVER w) * 100 AS ret_13d,
        AVG(close) OVER (PARTITION BY ticker ORDER BY date
            ROWS BETWEEN {C.MA50_PERIOD - 1} PRECEDING AND CURRENT ROW) AS ma50_raw,
        AVG(close) OVER (PARTITION BY ticker ORDER BY date
            ROWS BETWEEN {C.MA200_PERIOD - 1} PRECEDING AND CURRENT ROW) AS ma200_raw,
        MAX(close) OVER (PARTITION BY ticker ORDER BY date
            ROWS BETWEEN {C.NH_PERIOD - 1} PRECEDING AND CURRENT ROW) AS high_52w_raw,
        MIN(close) OVER (PARTITION BY ticker ORDER BY date
            ROWS BETWEEN {C.NH_PERIOD - 1} PRECEDING AND CURRENT ROW) AS low_52w_raw,
        MAX(SAFE_CAST(rs_rating AS FLOAT64)) OVER (PARTITION BY ticker ORDER BY date
            ROWS BETWEEN {C.LEADERS_COHORT_DAYS - 1} PRECEDING AND CURRENT ROW) AS rs_max_cohort
    FROM base
    WINDOW w AS (PARTITION BY ticker ORDER BY date)
)
SELECT
    * EXCEPT (ma50_raw, ma200_raw, high_52w_raw, low_52w_raw, rn, sector),
    IF(rn >= {C.MA50_PERIOD},  ma50_raw,     NULL) AS ma50,
    IF(rn >= {C.MA200_PERIOD}, ma200_raw,    NULL) AS ma200,
    IF(rn >= {C.NH_PERIOD},    high_52w_raw, NULL) AS high_52w,
    IF(rn >= {C.NH_PERIOD},    low_52w_raw,  NULL) AS low_52w
FROM windowed
WHERE date >= DATE_SUB(DATE '{target}', INTERVAL {first_day} DAY)
  AND ret_65d IS NOT NULL
ORDER BY date, ticker
"""


def q2_sql(day):
    return f"""
WITH base AS (
    SELECT m.ticker, m.date, m.close, m.volume, m.rs_rating,
           COALESCE(NULLIF(TRIM(cp.sector), ''), 'Unknown') AS sector
    FROM `{C.PRICE_TABLE}` m
    JOIN `{C.PROFILE_TABLE}` cp ON m.ticker = cp.ticker   -- only tickers in company_profile (as v2.8)
    WHERE m.date BETWEEN DATE_SUB(DATE '{day}', INTERVAL 400 DAY) AND DATE '{day}'
      AND {_exclude_sql()}
    QUALIFY ROW_NUMBER() OVER (PARTITION BY m.ticker, m.date ORDER BY m.close) = 1
),
windowed AS (
    SELECT ticker, date, close, volume, rs_rating, sector,
        ROW_NUMBER() OVER w AS rn,
        SAFE_DIVIDE(close - LAG(close, 65) OVER w, LAG(close, 65) OVER w) * 100 AS ret_65d,
        SAFE_DIVIDE(close - LAG(close, 21) OVER w, LAG(close, 21) OVER w) * 100 AS ret_21d,
        SAFE_DIVIDE(close - LAG(close, 13) OVER w, LAG(close, 13) OVER w) * 100 AS ret_13d,
        MAX(close) OVER (PARTITION BY ticker ORDER BY date
            ROWS BETWEEN {C.NH_PERIOD - 1} PRECEDING AND CURRENT ROW) AS high_52w_raw,
        AVG(volume) OVER (PARTITION BY ticker ORDER BY date
            ROWS BETWEEN {C.MA50_PERIOD - 1} PRECEDING AND CURRENT ROW) AS vol_ma50
    FROM base
    WINDOW w AS (PARTITION BY ticker ORDER BY date)
)
SELECT * EXCEPT (high_52w_raw),
       IF(rn >= {C.NH_PERIOD}, high_52w_raw, NULL) AS high_52w
FROM windowed
WHERE date = DATE '{day}'
  AND ret_65d IS NOT NULL
"""


def daily_breadth(df):
    rs_num = pd.to_numeric(df["rs_rating"], errors="coerce")
    rs_cohort = pd.to_numeric(df["rs_max_cohort"], errors="coerce")
    is_ldr = rs_cohort >= C.LEADERS_RS_MIN
    ret_1d = pd.to_numeric(df["ret_1d"], errors="coerce").round(6)   # rounded so an exact 4% move counts
    pct_off_hi = (df["close"] / df["high_52w"] - 1) * 100

    d = df.assign(
        up1=(ret_1d >= C.BIG_MOVE_1D).astype(int),
        dn1=(ret_1d <= -C.BIG_MOVE_1D).astype(int),
        up65=(df["ret_65d"] >= 25).astype(int),
        up21=(df["ret_21d"] >= C.THRESHOLD_21D).astype(int),
        up13=(df["ret_13d"] >= C.THRESHOLD_13D).astype(int),
        dn65=(df["ret_65d"] <= -25).astype(int),
        dn21=(df["ret_21d"] <= -C.THRESHOLD_21D).astype(int),
        dn13=(df["ret_13d"] <= -C.THRESHOLD_13D).astype(int),
        has50=df["ma50"].notna().astype(int),
        abv50=(df["ma50"].notna() & (df["close"] > df["ma50"])).astype(int),
        has200=df["ma200"].notna().astype(int),
        abv200=(df["ma200"].notna() & (df["close"] > df["ma200"])).astype(int),
        is_nh=(df["close"] >= df["high_52w"] * C.NH_52W_HIGH_PROXIMITY).astype(int),
        is_nl=(df["close"] <= df["low_52w"] * C.NH_52W_LOW_PROXIMITY).astype(int),
        is_leader=is_ldr.astype(int),
        ldr_pressure=(is_ldr & ((df["close"] < df["ma50"]) |
                                (pct_off_hi <= C.LEADERS_PRESSURE_OFF_HI))).astype(int),
        ldr_abv50=(is_ldr & (df["close"] > df["ma50"])).astype(int),
        is_momentum_pool=((df["ret_65d"] >= C.FILTER_RET_65D) & (rs_num >= C.FILTER_RS)).astype(int),
    )
    out = (d.groupby("date")
             .agg(count_up1=("up1", "sum"), count_dn1=("dn1", "sum"),
                  count_65d=("up65", "sum"), count_21d=("up21", "sum"), count_13d=("up13", "sum"),
                  count_dn65=("dn65", "sum"), count_dn21=("dn21", "sum"), count_dn13=("dn13", "sum"),
                  sum_ma50=("abv50", "sum"), n_ma50=("has50", "sum"),
                  sum_ma200=("abv200", "sum"), n_ma200=("has200", "sum"),
                  new_highs=("is_nh", "sum"), new_lows=("is_nl", "sum"),
                  n_stocks=("ticker", "count"), leaders_total=("is_leader", "sum"),
                  leaders_pressure=("ldr_pressure", "sum"), leaders_abv50=("ldr_abv50", "sum"),
                  momentum_pool=("is_momentum_pool", "sum"))
             .reset_index().sort_values("date").reset_index(drop=True))
    out["date"] = pd.to_datetime(out["date"])
    out["pct_ma50"] = out["sum_ma50"] / out["n_ma50"].replace(0, np.nan) * 100
    out["pct_ma200"] = out["sum_ma200"] / out["n_ma200"].replace(0, np.nan) * 100
    out["net_highs"] = out["new_highs"] - out["new_lows"]
    out["pct_net_highs"] = out["net_highs"] / out["n_stocks"] * 100
    out["net_highs_ma"] = out["net_highs"].rolling(C.NET_HIGHS_MA_PERIOD, min_periods=1).mean()
    out["pct_net_highs_ma"] = out["pct_net_highs"].rolling(C.NET_HIGHS_MA_PERIOD, min_periods=1).mean()
    out["ratio_65d"] = out["count_65d"] / out["count_dn65"].replace(0, _RATIO_DN_FLOOR)
    out["ratio_21d"] = out["count_21d"] / out["count_dn21"].replace(0, _RATIO_DN_FLOOR)
    out["ratio_13d"] = out["count_13d"] / out["count_dn13"].replace(0, _RATIO_DN_FLOOR)
    ldr_denom = out["leaders_total"].replace(0, np.nan)
    out["ldr_pct_pressure"] = out["leaders_pressure"] / ldr_denom * 100
    out["ldr_pct_abv50"] = out["leaders_abv50"] / ldr_denom * 100
    out["ldr_pct_pressure_ma"] = out["ldr_pct_pressure"].rolling(C.NET_HIGHS_MA_PERIOD, min_periods=1).mean()
    return out


def _classify_regime(df):
    r65 = df["ratio_65d"]
    valid = r65.notna()
    nh = df["pct_net_highs_ma"] if C.REGIME_USE_NH_MA else df["pct_net_highs"]
    bear = valid & ((r65 < C.BEAR_RATIO_65D) | (nh < C.NET_HIGHS_BEAR) | (df["pct_ma50"] < C.MA50_BEAR))
    bull = valid & ((r65 >= C.BULL_RATIO_65D) & (nh > 0) & (df["pct_ma50"] > C.MA50_BULL))
    regime = pd.Series("CHOPPY", index=df.index)
    regime[bear] = "BEAR/RISK-OFF"
    regime[bull] = "BULLISH"
    return regime


def _confirm_regime(raw, n):
    run_id = (raw != raw.shift()).cumsum()
    run_pos = raw.groupby(run_id).cumcount()
    return raw.where(run_pos >= n - 1).ffill().fillna("CHOPPY")


def drop_partial_last_day(df_raw):
    """FIX-9 from v2.8. Returns (df, dropped_day_or_None)."""
    n_by_day = df_raw.groupby("date")["ticker"].nunique().sort_index()
    if len(n_by_day) > 21:
        last_day, last_n = n_by_day.index[-1], int(n_by_day.iloc[-1])
        ref_n = float(n_by_day.iloc[-21:-1].median())
        if last_n < C.PARTIAL_DAY_MIN_FRAC * ref_n:
            return df_raw[df_raw["date"] != last_day], last_day
    return df_raw, None


def compute(df_raw, df_today, target):
    """Returns (breadth, top20, sectors) for the display window."""
    breadth = daily_breadth(df_raw)
    breadth["regime_raw"] = _classify_regime(breadth)
    breadth["regime"] = _confirm_regime(breadth["regime_raw"], C.REGIME_CONFIRM_DAYS)
    first_shown = pd.Timestamp(target) - pd.Timedelta(days=C.DISPLAY_DAYS)
    breadth = breadth[breadth["date"] >= first_shown].reset_index(drop=True)   # fix c

    t = df_today.copy()
    t["rs_rating"] = pd.to_numeric(t["rs_rating"], errors="coerce")
    t["vol_ratio"] = t["volume"] / t["vol_ma50"].replace(0, np.nan)
    t["new_high"] = (t["close"] >= t["high_52w"] * C.NH_52W_HIGH_PROXIMITY).fillna(False)
    t["pct_off_high"] = (t["close"] / t["high_52w"] - 1) * 100
    top20 = (t[(t["ret_65d"] >= C.FILTER_RET_65D) & (t["rs_rating"] >= C.FILTER_RS)
               & (t["vol_ratio"] >= C.FILTER_VOL_RATIO)]
             .sort_values(["ret_65d", "ret_13d"], ascending=[False, False])
             .head(20).reset_index(drop=True))
    sectors = (t[t["ret_65d"] >= C.FILTER_RET_65D].groupby("sector").size()
               .sort_values(ascending=True).rename("count").reset_index())
    return breadth, top20, sectors


def _num(v, nd=3):
    if v is None or (isinstance(v, float) and not np.isfinite(v)) or pd.isna(v):
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    return round(float(v), nd)


BREADTH_FIELDS = ["count_up1", "count_dn1", "count_65d", "count_21d", "count_13d", "count_dn65", "count_dn21", "count_dn13",
                  "pct_ma50", "pct_ma200", "new_highs", "new_lows", "net_highs", "net_highs_ma",
                  "n_stocks", "leaders_total", "ldr_pct_pressure", "ldr_pct_pressure_ma",
                  "ldr_pct_abv50", "momentum_pool", "ratio_65d", "ratio_21d", "ratio_13d"]
TOP20_FIELDS = ["ticker", "sector", "ret_65d", "ret_21d", "ret_13d", "rs_rating", "vol_ratio",
                "pct_off_high", "new_high"]


def to_json(breadth, top20, sectors, generated_at):
    data = {
        "generated_at": generated_at,
        "config": {
            "BULL_RATIO": C.BULL_RATIO_65D, "BEAR_RATIO": C.BEAR_RATIO_65D,
            "MA50_BULL": C.MA50_BULL, "MA50_BEAR": C.MA50_BEAR,
            "CASCADE_65": C.CASCADE_65D_MIN, "CASCADE_13": C.CASCADE_13D_MAX,
            "LEADERS_RS": C.LEADERS_RS_MIN, "COHORT_DAYS": C.LEADERS_COHORT_DAYS,
            "OFF_HI": C.LEADERS_PRESSURE_OFF_HI, "TH21": C.THRESHOLD_21D, "TH13": C.THRESHOLD_13D,
            "CONFIRM_DAYS": C.REGIME_CONFIRM_DAYS,
            "MOVE_1D": C.BIG_MOVE_1D, "MOVE_QUIET": C.BIG_MOVE_QUIET_PCT,
            "SECTOR_MOD": C.SECTOR_MODERATE, "SECTOR_STRONG": C.SECTOR_STRONG,
        },
        "breadth": [{"date": r.date.strftime("%Y-%m-%d"),
                     **{f: _num(getattr(r, f)) for f in BREADTH_FIELDS},
                     "regime": r.regime, "regime_raw": r.regime_raw}
                    for r in breadth.itertuples()],
        "top20": [{f: (_num(getattr(r, f)) if f not in ("ticker", "sector") else getattr(r, f))
                   for f in TOP20_FIELDS} for r in top20.itertuples()],
        "sectors": [{"sector": r.sector, "count": int(r.count)} for r in sectors.itertuples()],
    }
    return json.dumps(data, separators=(",", ":"), allow_nan=False)


def run(client, target):
    """Queries BigQuery and returns (json_text, summary_dict)."""
    df_raw = client.query(q1_sql(target)).to_dataframe()
    df_raw["date"] = pd.to_datetime(df_raw["date"])
    for c in ["rs_rating", "rs_max_cohort", "close", "ma50", "ma200", "high_52w", "low_52w",
              "ret_65d", "ret_21d", "ret_13d"]:
        df_raw[c] = pd.to_numeric(df_raw[c], errors="coerce").astype(float)
    df_raw, dropped = drop_partial_last_day(df_raw)
    if df_raw.empty:
        raise RuntimeError("Breadth Q1 returned no rows")
    day = df_raw["date"].max().strftime("%Y-%m-%d")

    df_today = client.query(q2_sql(day)).to_dataframe()
    if df_today.empty:
        raise RuntimeError(f"Breadth Q2 returned 0 rows for {day}")
    for c in ["close", "volume", "vol_ma50", "high_52w", "rs_rating", "ret_65d", "ret_21d", "ret_13d"]:
        df_today[c] = pd.to_numeric(df_today[c], errors="coerce").astype(float)

    breadth, top20, sectors = compute(df_raw, df_today, day)
    last = breadth.iloc[-1]
    summary = {"date": day, "dropped_partial_day": None if dropped is None else dropped.strftime("%Y-%m-%d"),
               "regime": last["regime"], "regime_raw": last["regime_raw"],
               "n_stocks": int(last["n_stocks"]), "rows": len(breadth), "top20": len(top20)}
    return to_json(breadth, top20, sectors, pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")), summary
