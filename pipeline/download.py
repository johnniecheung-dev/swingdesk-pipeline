"""Step 1: download daily bars from Yahoo Finance.

Based on script1_download.py, with these changes:
  - no CSV files: returns one DataFrame that goes straight to the upload step
  - downloads only the days after the last stored day, like the Colab script.
    (Yahoo answers a multi-day request from its daily history, whose latest close can
    still be empty hours after the close; a request for new days only gets the
    finished bar. Seen on 22 Dec 2026.)
  - fills gaps: a ticker whose last stored bar is older than the last stored day
    (it failed or was blank before) is downloaded from the day after its last bar;
    a ticker with no history gets BACKFILL_NEW_YEARS
  - bars with no close are never stored: counted and reported as blank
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
    starts: dict = field(default_factory=dict)   # stored ticker name -> first date downloaded
    backfilled: dict = field(default_factory=dict)  # ticker -> {"from": last stored date or None, "rows": n}
    blank_dropped: dict = field(default_factory=dict)  # date -> rows dropped because Yahoo gave no close
    blank_tickers: dict = field(default_factory=dict)  # ticker -> dates Yahoo sent with no close
    last_stored: object = None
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
            if drop_today:
                df = df[df["date"] < today_ny]
            # Drop entries without a close BEFORE de-duplicating, so an empty entry can never replace
            # a real bar with the same date. Dates that have no real bar at all are reported as blank.
            has_close = pd.to_numeric(df["close"], errors="coerce").notna()
            blank_dates = sorted(set(df.loc[~has_close, "date"].dt.date) - set(df.loc[has_close, "date"].dt.date))
            df = df[has_close].sort_values("date").drop_duplicates("date", keep="last")
            df.attrs["blank_dates"] = blank_dates
            splits = []
            for ev in ((res.get("events") or {}).get("splits") or {}).values():
                d = pd.to_datetime(ev["date"], unit="s", utc=True).tz_convert(tz).date()
                splits.append({"ticker": ticker, "date": d,
                               "ratio": f'{ev.get("numerator")}:{ev.get("denominator")}'})
            if df.empty:
                return df, splits, (BLANK_REASON if blank_dates else "no complete bar")
            return df, splits, None
        except Exception as e:  # network errors, bad JSON
            if attempt == C.MAX_RETRIES:
                return pd.DataFrame(), [], str(e)[:200]
            time.sleep(5.0 * attempt + random.uniform(0, 1))
    return pd.DataFrame(), [], "max retries exceeded (429)"


BLANK_REASON = "blank: Yahoo sent the day with no close"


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


def last_stored_bars(client):
    """Last stored date for every ticker in the price table (all history)."""
    df = client.query(f"""
        SELECT ticker, MAX(date) AS last_date
        FROM `{C.PRICE_TABLE}`
        GROUP BY ticker
    """).to_dataframe()
    return dict(zip(df["ticker"], pd.to_datetime(df["last_date"])))


def _key(t):
    return "VIX" if t == "^VIX" else t


def _run_pass(tickers, starts, end_ts, today_ny, drop_today):
    frames, splits, failed, blanks = [], [], {}, {}
    done = 0
    with ThreadPoolExecutor(max_workers=C.MAX_WORKERS) as ex:
        futs = {ex.submit(fetch_ticker, t, int(starts[t].tz_localize(NY).timestamp()),
                          end_ts, today_ny, drop_today): t for t in tickers}
        for fut in as_completed(futs):
            t = futs[fut]
            df, sp, err = fut.result()
            if df.attrs.get("blank_dates"):
                blanks[t] = df.attrs["blank_dates"]
            splits += [x for x in sp if x["date"] >= starts[t].date()]
            if err:
                failed[t] = err
            else:
                df = df[df["date"] >= starts[t]]
                df.insert(0, "ticker", _key(t))
                frames.append(df)
            done += 1
            if done % 250 == 0:
                print(f"   {done}/{len(tickers)} done, {len(failed)} failed so far")
    return frames, splits, failed, blanks


def run(client, end_date=None, force=False):
    """Download the days after the last stored day (force: the last stored day again, too)."""
    now_ny = pd.Timestamp.now(tz=NY)
    today_ny = now_ny.tz_localize(None).normalize()
    end = pd.Timestamp(end_date).normalize() if end_date else today_ny
    drop_today = end >= today_ny and now_ny.strftime("%H:%M") < C.MARKET_CLOSE_BUFFER

    stored = recent_stored_dates(client, C.STALE_TRADING_DAYS)
    last_stored = stored[0] if stored else None
    if last_stored is None:
        start = today_ny - pd.Timedelta(days=1)
    else:
        start = last_stored if force else last_stored + pd.Timedelta(days=1)
    if start > end:
        return DownloadResult(status="no_new_day", start_date=start, latest_date=last_stored,
                              message=f"No new trading day: last stored day is {last_stored.date()}.")

    end_ts = int((end + pd.Timedelta(days=1)).tz_localize(NY).timestamp())
    print(f"Last stored date: {last_stored.date() if last_stored is not None else 'none'}")
    print(f"Download window : {start.date()} → {end.date()}"
          + ("  (today's bar dropped: session not finished)" if drop_today else ""))

    # Weekend / holiday check on the reference ticker
    ref, _, err = fetch_ticker(C.REFERENCE_TICKER, int(start.tz_localize(NY).timestamp()), end_ts,
                               today_ny, drop_today)
    if err == BLANK_REASON:      # a new day exists, but SPY came back blank: go on, it counts as a failure
        latest = pd.Timestamp(max(ref.attrs["blank_dates"]))
    elif err in ("no data", "no complete bar"):
        return DownloadResult(status="no_new_day", latest_date=last_stored, start_date=start,
                              message=f"No new trading day: {C.REFERENCE_TICKER} has no bar after "
                                      f"{last_stored.date() if last_stored is not None else 'none'}.")
    elif err:
        raise RuntimeError(f"Reference ticker {C.REFERENCE_TICKER} failed: {err}")
    else:
        latest = ref["date"].max()
    if not force and last_stored is not None and latest <= last_stored:
        return DownloadResult(status="no_new_day", latest_date=latest, start_date=start,
                              message=f"No new trading day: {C.REFERENCE_TICKER}'s latest bar is "
                                      f"{latest.date()}, already stored.")

    tickers = load_universe(client)
    last = last_stored_bars(client)
    stale_since = stored[min(len(stored), C.STALE_TRADING_DAYS) - 1] if stored else start

    # Each ticker starts at the window start, or earlier if it is missing stored days:
    #   last stored bar older than the last stored day -> from the day after that bar
    #   no stored bars at all                          -> BACKFILL_NEW_YEARS of history
    starts, backfill = {}, {}
    for t in tickers:
        d = last.get(_key(t))
        if d is None:
            starts[t] = (today_ny - pd.DateOffset(years=C.BACKFILL_NEW_YEARS)).normalize()
            backfill[t] = None
        elif last_stored is not None and d < last_stored and d + pd.Timedelta(days=1) < start:
            starts[t] = d.normalize() + pd.Timedelta(days=1)
            backfill[t] = d.date()
        else:
            starts[t] = start
    stale_before = {t for t in tickers if last.get(_key(t)) is None or last[_key(t)] < stale_since}
    if backfill:
        print(f"Catching up {len(backfill)} ticker(s) with missing days: "
              + ", ".join(f"{t} (after {d or 'no history'})" for t, d in sorted(backfill.items())[:50]))

    print(f"Downloading {len(tickers)} tickers, {C.MAX_WORKERS} workers, "
          f"{C.MIN_INTERVAL}s between requests…")
    t0 = time.time()
    frames, splits, failed, blanks = _run_pass(tickers, starts, end_ts, today_ny, drop_today)
    retry = [t for t in failed if t not in stale_before]
    if retry:
        print(f"Second pass over {len(retry)} failed tickers in {C.RETRY_PASS_PAUSE_SEC}s…")
        time.sleep(C.RETRY_PASS_PAUSE_SEC)
        f2, s2, failed2, b2 = _run_pass(retry, starts, end_ts, today_ny, drop_today)
        frames += f2
        splits += s2
        for t in retry:
            failed.pop(t, None)
            blanks.pop(t, None)
        blanks.update(b2)
        failed.update(failed2)
    print(f"Download finished in {(time.time() - t0) / 60:.1f} min")

    prices = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["ticker", "date", "open", "high", "low", "close", "volume"])
    prices["date"] = pd.to_datetime(prices["date"])
    for c in ["open", "high", "low", "close"]:
        prices[c] = pd.to_numeric(prices[c], errors="coerce").astype(float)
    prices["volume"] = pd.to_numeric(prices["volume"], errors="coerce").round().astype("Int64")

    # Bars with no close were already left out by fetch_ticker; count them per day for the report.
    # The day stays missing for that ticker, and the next run downloads it again (gap catch-up).
    prices = prices[prices["close"].notna()].reset_index(drop=True)
    blank_dropped = {}
    for ds in blanks.values():
        for d in ds:
            blank_dropped[d] = blank_dropped.get(d, 0) + 1
    blank_dropped = dict(sorted(blank_dropped.items()))

    # Still stale after this download: listed, but no bar in the last STALE_TRADING_DAYS
    fresh = set(prices.loc[prices["date"] >= stale_since, "ticker"])
    stale = {t: (None if last.get(_key(t)) is None else last[_key(t)].date())
             for t in tickers if _key(t) not in fresh and t in stale_before}
    rows = prices.groupby("ticker").size()
    backfilled = {t: {"from": d, "rows": int(rows.get(_key(t), 0))} for t, d in backfill.items()}
    prices["date"] = prices["date"].dt.date

    res = DownloadResult(status="ok", prices=prices, splits=splits, failed=failed,
                         attempted=len(tickers),
                         expected=len(tickers) - len([t for t in stale_before if t in failed]),
                         start_date=start, latest_date=latest, stale=stale)
    res.starts = {_key(t): d.date() for t, d in starts.items()}
    res.backfilled = backfilled
    res.blank_dropped = blank_dropped
    res.blank_tickers = {_key(t): v for t, v in blanks.items()}
    res.last_stored = last_stored
    return res
