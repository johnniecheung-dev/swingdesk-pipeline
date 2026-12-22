"""Step 1: download daily bars from Yahoo Finance.

Based on script1_download.py, with these changes:
  - no CSV files: returns one DataFrame that goes straight to the upload step
  - re-downloads the last REDOWNLOAD_TRADING_DAYS stored trading days (fix #7)
  - stops cleanly on weekends and holidays (checks SPY first)
  - drops a bar dated today if the US session has not finished
  - the rate gate runs before every request, retries included
  - one more pass over failed tickers after a pause
  - asks Yahoo for split events, for the split report
  - the batch pause is gone (it never paused the workers)
"""
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import pandas as pd
import requests

from . import config as C

NY = "America/New_York"

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://finance.yahoo.com/",
}

_gate_lock = threading.Lock()
_last_request = {"t": 0.0}
_local = threading.local()


def _gate():
    """At least MIN_INTERVAL seconds between any two requests, across all threads."""
    with _gate_lock:
        gap = C.MIN_INTERVAL - (time.time() - _last_request["t"])
        if gap > 0:
            time.sleep(gap)
        _last_request["t"] = time.time()


def _session():
    if not hasattr(_local, "s"):
        s = requests.Session()
        s.headers.update(_HEADERS)
        _local.s = s
    return _local.s


@dataclass
class DownloadResult:
    status: str                      # "ok", "no_new_day"
    prices: pd.DataFrame = None      # ticker, date, open, high, low, close, volume
    splits: list = field(default_factory=list)   # Yahoo split events in the window
    failed: dict = field(default_factory=dict)   # ticker -> reason
    attempted: int = 0
    expected: int = 0                # attempted minus tickers already stale before this run
    start_date: object = None
    latest_date: object = None
    stale: dict = field(default_factory=dict)    # ticker -> last stored date (or None)
    message: str = ""

    @property
    def success_rate(self):
        ok = self.prices["ticker"].nunique() if self.prices is not None else 0
        return ok / self.expected if self.expected else 0.0


def fetch_ticker(ticker, start_ts, end_ts, today_ny, drop_today):
    """Returns (DataFrame, split_events, error_or_None)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    params = {"period1": start_ts, "period2": end_ts, "interval": "1d",
              "includeAdjustedClose": "true", "events": "split"}
    for attempt in range(1, C.MAX_RETRIES + 1):
        _gate()
        try:
            r = _session().get(url, params=params, timeout=15)
            if r.status_code == 429:
                wait = 5.0 * 2 ** (attempt - 1) + random.uniform(0, 2)
                print(f"   429 rate limit ({ticker}), waiting {wait:.1f}s ({attempt}/{C.MAX_RETRIES})")
                time.sleep(wait)
                continue
            if r.status_code == 404:
                return pd.DataFrame(), [], "not found (404)"
            r.raise_for_status()
            res = (r.json().get("chart") or {}).get("result")
            if not res or not res[0].get("timestamp"):
                return pd.DataFrame(), [], "no data"
            res = res[0]
            tz = (res.get("meta") or {}).get("exchangeTimezoneName") or NY
            q = res["indicators"]["quote"][0]
            dates = (pd.to_datetime(res["timestamp"], unit="s", utc=True)
                       .tz_convert(tz).tz_localize(None).normalize())
            df = pd.DataFrame({"date": dates, "open": q.get("open"), "high": q.get("high"),
                               "low": q.get("low"), "close": q.get("close"),
                               "volume": q.get("volume")})
            df = df.sort_values("date").drop_duplicates("date", keep="last")
            if drop_today:
                df = df[df["date"] < today_ny]
            splits = []
            for ev in ((res.get("events") or {}).get("splits") or {}).values():
                d = pd.to_datetime(ev["date"], unit="s", utc=True).tz_convert(tz).date()
                splits.append({"ticker": ticker, "date": d,
                               "ratio": f'{ev.get("numerator")}:{ev.get("denominator")}'})
            if df.empty:
                return df, splits, "no complete bar"
            return df, splits, None
        except Exception as e:  # network errors, bad JSON
            if attempt == C.MAX_RETRIES:
                return pd.DataFrame(), [], str(e)[:200]
            time.sleep(5.0 * attempt + random.uniform(0, 1))
    return pd.DataFrame(), [], "max retries exceeded (429)"


def _run_pass(tickers, start_ts, end_ts, today_ny, drop_today):
    frames, splits, failed = [], [], {}
    done = 0
    with ThreadPoolExecutor(max_workers=C.MAX_WORKERS) as ex:
        futs = {ex.submit(fetch_ticker, t, start_ts, end_ts, today_ny, drop_today): t for t in tickers}
        for fut in as_completed(futs):
            t = futs[fut]
            df, sp, err = fut.result()
            splits += sp
            if err:
                failed[t] = err
            else:
                df.insert(0, "ticker", "VIX" if t == "^VIX" else t)
                frames.append(df)
            done += 1
            if done % 250 == 0:
                print(f"   {done}/{len(tickers)} done, {len(failed)} failed so far")
    return frames, splits, failed


def load_universe(client):
    df = client.query(f"""
        SELECT DISTINCT TRIM(ticker) AS ticker
        FROM `{C.PROFILE_TABLE}`
        WHERE ticker IS NOT NULL AND TRIM(ticker) != ''
          AND COALESCE(delisted, FALSE) = FALSE
    """).to_dataframe()
    tickers = sorted(t for t in df["ticker"].astype(str) if len(t) <= C.MAX_TICKER_LEN)
    if not tickers:
        raise RuntimeError("No listed tickers returned from company_profile")
    return tickers


def recent_stored_dates(client, n):
    """The last n distinct dates in the price table (newest first)."""
    df = client.query(f"""
        SELECT DISTINCT date FROM `{C.PRICE_TABLE}`
        WHERE date >= DATE_SUB(CURRENT_DATE(), INTERVAL 45 DAY)
        ORDER BY date DESC LIMIT {int(n)}
    """).to_dataframe()
    if df.empty:  # long gap: fall back to the latest date overall
        df = client.query(f"SELECT MAX(date) AS date FROM `{C.PRICE_TABLE}`").to_dataframe().dropna()
    return [pd.Timestamp(d) for d in df["date"]]


def stale_tickers(client, tickers, since):
    """Listed tickers with no stored bar on or after `since` (likely delisted or renamed)."""
    df = client.query(f"""
        SELECT ticker, MAX(date) AS last_date
        FROM `{C.PRICE_TABLE}`
        WHERE date >= DATE_SUB(CURRENT_DATE(), INTERVAL 400 DAY)
        GROUP BY ticker
    """).to_dataframe()
    last = dict(zip(df["ticker"], pd.to_datetime(df["last_date"])))
    out = {}
    for t in tickers:
        key = "VIX" if t == "^VIX" else t
        d = last.get(key)
        if d is None or d < since:
            out[t] = None if d is None else d.date()
    return out


def run(client, end_date=None):
    now_ny = pd.Timestamp.now(tz=NY)
    today_ny = now_ny.tz_localize(None).normalize()
    end = pd.Timestamp(end_date).normalize() if end_date else today_ny
    drop_today = end >= today_ny and now_ny.strftime("%H:%M") < C.MARKET_CLOSE_BUFFER

    stored = recent_stored_dates(client, C.REDOWNLOAD_TRADING_DAYS + C.STALE_TRADING_DAYS)
    last_stored = stored[0] if stored else None
    window = stored[:C.REDOWNLOAD_TRADING_DAYS]
    start = min(window) if window else today_ny - pd.Timedelta(days=1)

    start_ts = int(start.tz_localize(NY).timestamp())
    end_ts = int((end + pd.Timedelta(days=1)).tz_localize(NY).timestamp())
    print(f"Last stored date: {last_stored.date() if last_stored is not None else 'none'}")
    print(f"Download window : {start.date()} → {end.date()}"
          + ("  (today's bar dropped: session not finished)" if drop_today else ""))

    # Weekend / holiday check on the reference ticker
    ref, _, err = fetch_ticker(C.REFERENCE_TICKER, start_ts, end_ts, today_ny, drop_today)
    if err or ref.empty:
        raise RuntimeError(f"Reference ticker {C.REFERENCE_TICKER} failed: {err}")
    latest = ref["date"].max()
    if last_stored is not None and latest <= last_stored:
        return DownloadResult(status="no_new_day", latest_date=latest, start_date=start,
                              message=f"No new trading day: {C.REFERENCE_TICKER}'s latest bar is "
                                      f"{latest.date()}, already stored.")

    tickers = load_universe(client)
    stale_since = stored[min(len(stored), C.STALE_TRADING_DAYS) - 1] if stored else start
    stale = stale_tickers(client, tickers, stale_since)

    print(f"Downloading {len(tickers)} tickers, {C.MAX_WORKERS} workers, "
          f"{C.MIN_INTERVAL}s between requests…")
    t0 = time.time()
    frames, splits, failed = _run_pass(tickers, start_ts, end_ts, today_ny, drop_today)
    retry = [t for t in failed if t not in stale]
    if retry:
        print(f"Second pass over {len(retry)} failed tickers in {C.RETRY_PASS_PAUSE_SEC}s…")
        time.sleep(C.RETRY_PASS_PAUSE_SEC)
        f2, s2, failed2 = _run_pass(retry, start_ts, end_ts, today_ny, drop_today)
        frames += f2
        splits += s2
        for t in retry:
            failed.pop(t, None)
        failed.update(failed2)
    print(f"Download finished in {(time.time() - t0) / 60:.1f} min")

    prices = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["ticker", "date", "open", "high", "low", "close", "volume"])
    prices["date"] = pd.to_datetime(prices["date"])
    prices = prices[prices["date"] >= start].copy()
    for c in ["open", "high", "low", "close"]:
        prices[c] = pd.to_numeric(prices[c], errors="coerce").astype(float)
    prices["volume"] = pd.to_numeric(prices["volume"], errors="coerce").round().astype("Int64")
    prices["date"] = prices["date"].dt.date

    splits = [s for s in splits if s["date"] >= start.date()]
    res = DownloadResult(status="ok", prices=prices, splits=splits, failed=failed,
                         attempted=len(tickers),
                         expected=len(tickers) - len([t for t in stale if t in failed]),
                         start_date=start, latest_date=latest, stale=stale)
    return res
