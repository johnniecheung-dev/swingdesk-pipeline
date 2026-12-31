"""Historical watchlist: which stocks qualified on each past day, plus charts to today.

  BigQuery table `watchlist_daily` (one row per stock per day it qualified)
    - backfill():  rebuilds the last WL_HISTORY_MONTHS from stored prices, in one pass.
                   Rows are marked source='backfill'. Days that already have live rows
                   are left alone.
    - save_live(): each nightly run stores that day's live watchlist (source='live'),
                   exactly as the page showed it (earnings from Yahoo).
  Website files (built every run)
    - history/dates.json        list of days with a stored watchlist
    - history/<day>.json        that day's rows (same fields as the live table)
    - charts/<TICKER>.json      one chart per stock that qualified in the period, from
                                about 6 months before its first qualifying day to today

Indicators and signals use the same rules as watchlist.py, calculated over each stock's
whole history in one pass. Because EMAs and signal cool-downs depend on where the
calculation starts, a rebuilt day can differ slightly from what the live page showed.
Past earnings dates come from `historical_earnings` (next earnings on or after the day).
A backfill applies today's dollar-volume minimum; days already stored keep
their stocks. `qualified` in series() leaves it out, so the study modes are unchanged.
"""
import json

import numpy as np
import pandas as pd
from google.cloud import bigquery

from . import config as C
from . import watchlist as W

WARMUP_DAYS = 460          # calendar days before the first history day (SMA200, signals)
CHART_LEAD_BARS = 256      # bars kept before a stock's first qualifying day (≈ 1 year, for the 1Y chart)
NEW_HIGH_BARS = 126        # RS-line / price "new high" look-back on the history charts

TABLE = f"{C.PROJECT}.{C.DATASET}.watchlist_daily"
EARNINGS_TABLE = f"{C.PROJECT}.{C.DATASET}.historical_earnings"

SCHEMA = [
    bigquery.SchemaField("date", "DATE"), bigquery.SchemaField("ticker", "STRING"),
    bigquery.SchemaField("open", "FLOAT64"), bigquery.SchemaField("close", "FLOAT64"),
    bigquery.SchemaField("low", "FLOAT64"), bigquery.SchemaField("high", "FLOAT64"),
    bigquery.SchemaField("ema10", "FLOAT64"), bigquery.SchemaField("ema20", "FLOAT64"),
    bigquery.SchemaField("sma50", "FLOAT64"), bigquery.SchemaField("sma200", "FLOAT64"),
    bigquery.SchemaField("atr_sma50", "FLOAT64"), bigquery.SchemaField("signal", "STRING"),
    bigquery.SchemaField("rsi", "FLOAT64"), bigquery.SchemaField("atr14_pct", "FLOAT64"),
    bigquery.SchemaField("rs", "FLOAT64"), bigquery.SchemaField("rs20dpct", "FLOAT64"),
    bigquery.SchemaField("signal_today", "STRING"), bigquery.SchemaField("sector", "STRING"),
    bigquery.SchemaField("industry", "STRING"), bigquery.SchemaField("specialty", "STRING"),
    bigquery.SchemaField("earnings", "DATE"), bigquery.SchemaField("source", "STRING"),
]
# page row key  <->  table column
KEYS = [("Date", "date"), ("Ticker", "ticker"), ("Open", "open"), ("Close", "close"),
        ("Low", "low"), ("High", "high"), ("EMA10", "ema10"), ("EMA20", "ema20"),
        ("SMA50", "sma50"), ("SMA200", "sma200"), ("ATR-SMA50", "atr_sma50"),
        ("Signal", "signal"), ("RSI", "rsi"), ("ATR14_pct", "atr14_pct"), ("RS", "rs"),
        ("RS20dpct", "rs20dpct"), ("Signal_today", "signal_today"), ("Sector", "sector"),
        ("Industry", "industry"), ("Specialty", "specialty"), ("Earnings", "earnings")]
_SIGS = [("new_launch_pad", "LP"), ("new_epr", "EPR"), ("new_bull_flag", "BF"),
         ("new_pocket_pivot", "PP"), ("new_reload", "RLD")]


# ── indicators over a whole series ───────────────────────────────────────
def series(data, bench):
    """One ticker's rows (sorted by date) -> DataFrame with every indicator and signal."""
    cd = data.reset_index(drop=True).copy()
    c = cd["close"]
    cd["EMA10"] = c.ewm(span=10, adjust=False).mean()
    cd["EMA20"] = c.ewm(span=20, adjust=False).mean()
    cd["EMA50"] = c.ewm(span=50, adjust=False).mean()
    cd["EMA200"] = c.ewm(span=200, adjust=False).mean()
    cd["SMA50"] = c.rolling(50).mean()
    cd["SMA200"] = c.rolling(200).mean()
    cd["TR"] = pd.concat([cd["high"] - cd["low"], (cd["high"] - c.shift(1)).abs(),
                          (cd["low"] - c.shift(1)).abs()], axis=1).max(axis=1)
    cd["ATR"] = cd["TR"].rolling(window=C.ATR_PERIOD).mean()
    cd["ATR_PCT"] = cd["ATR"] / c * 100
    cd["StopLoss"] = cd["high"].rolling(window=C.CHANDELIER_LOOKBACK).max() - C.ATR_MULTIPLIER * cd["ATR"]
    cd["RSI"] = W.calc_RSI(c, 14)
    cd["Dist_SMA50_pct"] = (c - cd["SMA50"]) / cd["SMA50"] * 100
    cd["Dist_SMA200_pct"] = (c - cd["SMA200"]) / cd["SMA200"] * 100
    cd["SMA50_ATR_Multiple"] = np.where(cd["ATR"] > 0, (c - cd["SMA50"]) / cd["ATR"], np.nan)
    cd["bench_close"] = cd["date"].map(bench).ffill()
    cd["RS_Line"] = np.where(cd["bench_close"] > 0, c / cd["bench_close"], np.nan)
    cd["RS_Line_EMA21"] = cd["RS_Line"].ewm(span=21, adjust=False).mean()
    above = cd["RS_Line"] > cd["RS_Line_EMA21"]
    cd["RS_Line_cross_above"] = above & ~above.shift(1, fill_value=False)
    cd["launch_pad"] = W._lp(cd)
    cd["new_launch_pad"] = W._lp_new(cd)
    cd["new_epr"] = W._epr(cd)
    cd["new_bull_flag"] = W._bf(cd)
    cd["new_pocket_pivot"] = W._pp(cd)
    cd["new_reload"] = W._reload(cd)
    cd["TrailStop"], cd["trail_exit"], cd["trail_new"] = W.ema10_stop(cd)
    cd["GuideStop"], cd["guide_exit"], cd["guide_new"] = W.guide_stop(cd, cd[[c for c, _ in _SIGS]].fillna(False).any(axis=1))
    p25m = cd["SMA50_ATR_Multiple"].rolling(C.SWEETSPOT_LOOKBACK, min_periods=20).quantile(0.25)
    p25a = cd["ATR_PCT"].rolling(C.SWEETSPOT_LOOKBACK, min_periods=20).quantile(0.25)
    cd["sweet_spot"] = (cd["SMA50_ATR_Multiple"] <= p25m) & (cd["ATR_PCT"] <= p25a)
    prev_max = lambda s: s.rolling(NEW_HIGH_BARS, min_periods=20).max().shift(1)
    cd["RS_Line_new_high"] = cd["RS_Line"] >= prev_max(cd["RS_Line"])
    price_recent = (c >= prev_max(c)).astype(float).rolling(5, min_periods=1).max().astype(bool)
    cd["RS_Line_leads_price"] = cd["RS_Line_new_high"] & ~price_recent
    rs = cd[W.RS_COL]
    cd["qualified"] = ((rs >= C.RS_THRESHOLD) & (c >= cd["SMA200"]) & (c >= cd["SMA50"] * 1.0001)
                       & (cd["ATR_PCT"] >= C.ATR_PCT_MIN) & (pd.Series(np.arange(len(cd))) >= 29))
    return cd


def _sig_strings(cd):
    recent = {lbl: cd[col].astype(float).rolling(5, min_periods=1).max().astype(bool) for col, lbl in _SIGS}
    today = {lbl: cd[col].fillna(False).astype(bool) for col, lbl in _SIGS}
    def join(d):
        out = pd.Series("", index=cd.index)
        for _, lbl in _SIGS:
            out = out.where(~d[lbl], out + np.where(out == "", "", "+") + lbl)
        return out.replace("", None)
    return join(recent), join(today)


def compute_all(df, first_day, only=None):
    """df: watchlist query result. Returns (rows DataFrame in table columns, {ticker: series}).
    only: optional set of tickers to compute (the nightly chart build needs just these)."""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in ["close", "high", "low", "open", "rs_rating", "rs_rating_3m", "volume", "rs_change_20d_pct"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    bench = (df[df["ticker"] == C.RS_LINE_BENCHMARK][["date", "close"]]
             .drop_duplicates("date").set_index("date")["close"].sort_index())
    if bench.empty:
        raise RuntimeError(f"Benchmark {C.RS_LINE_BENCHMARK} not found")
    first_day = pd.Timestamp(first_day)
    rows, all_series = [], {}
    for ticker, data in df.groupby("ticker", sort=True):
        if (ticker == C.RS_LINE_BENCHMARK or len(data) < 30 or (only is not None and ticker not in only)
                or (data["sector"] == "Index").any()):   # SPY, QQQ, ^VIX are never candidates
            continue
        cd = series(data.sort_values("date"), bench)
        all_series[ticker] = cd
        q = (cd["qualified"] & (cd["date"] >= first_day)
             & (W.dollar_volume(cd["close"], cd["volume"]) >= C.DOLLAR_VOL_MIN))
        if not q.any():
            continue
        sig, sig_today = _sig_strings(cd)
        r = cd[q]
        rnd = lambda s, d: s.astype(float).round(d)
        rows.append(pd.DataFrame({
            "date": r["date"].dt.date, "ticker": ticker,
            "open": rnd(r["open"], 2), "close": rnd(r["close"], 2), "low": rnd(r["low"], 2),
            "high": rnd(r["high"], 2), "ema10": rnd(r["EMA10"], 2), "ema20": rnd(r["EMA20"], 2),
            "sma50": rnd(r["SMA50"], 2), "sma200": rnd(r["SMA200"], 2),
            "atr_sma50": rnd(r["SMA50_ATR_Multiple"], 2), "signal": sig[q],
            "rsi": rnd(cd["RSI"].ffill()[q], 1), "atr14_pct": rnd(r["ATR_PCT"], 2),
            "rs": rnd(r[W.RS_COL], 1), "rs20dpct": rnd(cd["rs_change_20d_pct"].ffill()[q], 1),
            "signal_today": sig_today[q],
            "sector": r["sector"].values, "industry": r["industry"].values,
            "specialty": r["specialty"].values,
        }))
    out = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=[f.name for f in SCHEMA])
    for col in ["sector", "industry", "specialty"]:
        out[col] = out[col].where(out[col].notna() & (out[col] != ""), None)
    return out, all_series


def add_earnings(client, rows):
    """Next earnings date on or after each row's date, from historical_earnings."""
    if rows.empty:
        rows["earnings"] = None
        return rows
    start = min(rows["date"])
    e = client.query(f"""
        SELECT DISTINCT ticker, DATE(earnings_date) AS ed
        FROM `{EARNINGS_TABLE}`
        WHERE earnings_date >= TIMESTAMP('{start:%Y-%m-%d}')
    """).to_dataframe()
    r = rows.copy()
    r["_d"] = pd.to_datetime(r["date"])
    if e.empty:
        r["earnings"] = None
        return r.drop(columns="_d")
    e["ed"] = pd.to_datetime(e["ed"])
    e = e.dropna().sort_values("ed")
    r = r.sort_values("_d")
    m = pd.merge_asof(r, e.rename(columns={"ed": "_e"}).assign(_k=lambda x: x["_e"]),
                      left_on="_d", right_on="_k", by="ticker", direction="forward")
    m["earnings"] = m["_e"].dt.date.where(m["_e"].notna(), None)
    return m.drop(columns=["_d", "_e", "_k"]).sort_values(["date", "ticker"]).reset_index(drop=True)


# ── BigQuery table ───────────────────────────────────────────────────────
def ensure_table(client):
    t = bigquery.Table(TABLE, schema=SCHEMA)
    t.time_partitioning = bigquery.TimePartitioning(type_=bigquery.TimePartitioningType.MONTH, field="date")
    t.clustering_fields = ["ticker"]
    client.create_table(t, exists_ok=True)


def _load(client, rows):
    df = rows[[f.name for f in SCHEMA]].copy()
    for f in SCHEMA:
        if f.field_type == "FLOAT64":
            df[f.name] = pd.to_numeric(df[f.name], errors="coerce").astype(float)
    client.load_table_from_dataframe(
        df, TABLE, job_config=bigquery.LoadJobConfig(schema=SCHEMA, write_disposition="WRITE_APPEND")
    ).result()


def live_rows_to_table(rows):
    """Watchlist page rows (live) -> table rows."""
    df = pd.DataFrame([{col: r.get(key) for key, col in KEYS} for r in rows])
    if df.empty:
        return pd.DataFrame(columns=[f.name for f in SCHEMA])
    df["date"] = pd.to_datetime(df["date"]).dt.date
    df["earnings"] = pd.to_datetime(df["earnings"], errors="coerce").dt.date
    df["earnings"] = df["earnings"].where(df["earnings"].notna(), None)
    df["source"] = "live"
    return df


def save_live(client, rows, day):
    ensure_table(client)
    client.query(f"DELETE FROM `{TABLE}` WHERE date = DATE '{day:%Y-%m-%d}'").result()
    df = live_rows_to_table(rows)
    if not df.empty:
        _load(client, df)
    return len(df)


def read_table(client, since):
    try:
        df = client.query(f"SELECT * FROM `{TABLE}` WHERE date >= DATE '{since:%Y-%m-%d}'").to_dataframe()
    except Exception as e:  # table not created yet
        if "Not found" in str(e):
            return pd.DataFrame(columns=[f.name for f in SCHEMA])
        raise
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df


def query_prices(client, end):
    end = pd.Timestamp(end)
    first_day = (end - pd.DateOffset(months=C.WL_HISTORY_MONTHS)).normalize()
    start = first_day - pd.Timedelta(days=WARMUP_DAYS)
    df = client.query(W.query_sql(f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}")).to_dataframe()
    return df, first_day


def backfill(client, end):
    """Rebuild the last WL_HISTORY_MONTHS into watchlist_daily. Returns (n_rows, n_days, series)."""
    ensure_table(client)
    df, first_day = query_prices(client, end)
    rows, all_series = compute_all(df, first_day)
    rows = add_earnings(client, rows)
    live_days = set(client.query(f"SELECT DISTINCT date FROM `{TABLE}` WHERE source = 'live'")
                    .to_dataframe()["date"].astype(str))
    rows = rows[~rows["date"].astype(str).isin(live_days)].copy()
    rows["source"] = "backfill"
    client.query(f"DELETE FROM `{TABLE}` WHERE source = 'backfill'").result()
    if not rows.empty:
        _load(client, rows)
    return len(rows), rows["date"].nunique(), all_series


# ── website files ────────────────────────────────────────────────────────
def _clean(v):
    if v is None:
        return None
    try:
        if pd.isna(v):          # NaN, NaT, pd.NA (e.g. no earnings date)
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, (np.floating,)):
        return None if not np.isfinite(v) else float(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    if pd.isna(v):
        return None
    return v


def chart_for(cd, first_qualified):
    start = max(0, int(np.searchsorted(cd["date"].values, np.datetime64(pd.Timestamp(first_qualified))))
                - CHART_LEAD_BARS)
    p = cd.iloc[start:].copy().reset_index(drop=True)
    return W._chart(p)


def sector_trend(t):
    """Stocks on the watchlist per sector per day, oldest day first (for the Sectors page charts)."""
    sector = t["sector"].astype("object").where(t["sector"].notna(), "").astype(str).replace("", "Unknown")
    n = pd.crosstab(t["date"].astype(str), sector).sort_index()
    return {"dates": list(n.index), "sectors": {s: [int(v) for v in n[s]] for s in n.columns}}


def company_names(client):
    """{ticker: company name} from company_profile."""
    t = client.query(f"""SELECT ticker, ANY_VALUE(company_name) AS name FROM `{C.PROFILE_TABLE}`
                         WHERE company_name IS NOT NULL GROUP BY ticker""").to_dataframe()
    return dict(zip(t["ticker"], t["name"]))


def site_files(table_rows, live_rows, live_day, all_series, caps=None, names=None):
    """Returns {relative path: text} for docs/history/* and docs/charts/*.
    caps: {(day, ticker): market cap}; days before collection started have none.
    names: {ticker: company name}, today's names used for every day."""
    caps = {**(caps or {}), **{(live_day, r["Ticker"]): r["MarketCap"] for r in live_rows or [] if r.get("MarketCap")}}
    t = table_rows.copy()
    if live_rows:
        t = t[t["date"].astype(str) != live_day]
        t = pd.concat([t, live_rows_to_table(live_rows)], ignore_index=True)
    files = {}
    if t.empty:
        files["history/dates.json"] = json.dumps({"dates": [], "criteria": {"rs": C.RS_THRESHOLD, "atr": C.ATR_PCT_MIN}})
        return files, 0
    t["date"] = t["date"].astype(str)
    dates = sorted(t["date"].unique(), reverse=True)
    dvol = {}                                   # (day, ticker) -> average dollar volume, from the stored prices
    for tk in t["ticker"].unique():
        cd = all_series.get(tk)
        if cd is not None and not cd.empty:
            v = W.dollar_volume(cd["close"], cd["volume"])
            dvol.update({(d, tk): int(round(x)) for d, x in zip(cd["date"].dt.strftime("%Y-%m-%d"), v) if pd.notna(x)})
    for day, g in t.groupby("date"):
        rows = [{key: _clean(r[col]) for key, col in KEYS} for _, r in g.sort_values("ticker").iterrows()]
        for r in rows:
            if (day, r["Ticker"]) in caps:
                r["MarketCap"] = caps[day, r["Ticker"]]
            if (day, r["Ticker"]) in dvol:
                r["DollarVol"] = dvol[day, r["Ticker"]]
            if (names or {}).get(r["Ticker"]):
                r["Company"] = names[r["Ticker"]]
        files[f"history/{day}.json"] = json.dumps({"asof": day, "rows": rows}, separators=(",", ":"))
    files["history/dates.json"] = json.dumps(
        {"dates": dates, "live": live_day, "criteria": {"rs": C.RS_THRESHOLD, "atr": C.ATR_PCT_MIN}},
        separators=(",", ":"))
    files["history/sectors.json"] = json.dumps(sector_trend(t), separators=(",", ":"))
    first = t.groupby("ticker")["date"].min()
    n = 0
    for tk, d0 in first.items():
        cd = all_series.get(tk)
        if cd is None or cd.empty:
            continue
        files[f"charts/{tk}.json"] = json.dumps(chart_for(cd, d0), separators=(",", ":"), allow_nan=False)
        n += 1
    return files, n
