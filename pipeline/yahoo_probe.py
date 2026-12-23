"""Read-only: show exactly what Yahoo returns for a few tickers, from wherever this runs.

  python -m pipeline.yahoo_probe [TICKERS]      comma-separated, default SPY

For each ticker, asks for the last 10 days of daily bars twice: as the pipeline does
(with events=split) and without the split events (as a plain request would), and prints
every entry Yahoo sends: its raw timestamp (UTC and New York), the date the pipeline
would give it, and open / high / low / close / volume, blanks included. Also prints the
'meta' fields that describe the latest session. Nothing is written anywhere.
"""
import sys

import pandas as pd

from . import download as D
from .report import Report

NY = "America/New_York"


def probe(ticker, with_events):
    now = pd.Timestamp.now(tz=NY)
    start = (now - pd.Timedelta(days=10)).normalize()
    end = (now + pd.Timedelta(days=1)).normalize()
    params = {"period1": int(start.timestamp()), "period2": int(end.timestamp()),
              "interval": "1d", "includeAdjustedClose": "true"}
    if with_events:
        params["events"] = "split"
    D._gate()
    r = D._session().get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}", params=params, timeout=15)
    head = [f"HTTP {r.status_code}; request period2 = {end} NY; asked at {now:%Y-%m-%d %H:%M:%S} NY"]
    if r.status_code != 200:
        return head + [r.text[:300]], pd.DataFrame()
    res = ((r.json().get("chart") or {}).get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        return head + ["No timestamps in the response."], pd.DataFrame()
    meta = res.get("meta") or {}
    for k in ["exchangeTimezoneName", "regularMarketTime", "regularMarketPrice", "chartPreviousClose",
              "currentTradingPeriod", "dataGranularity"]:
        v = meta.get(k)
        if k == "regularMarketTime" and v:
            v = f"{v} = {pd.to_datetime(v, unit='s', utc=True).tz_convert(NY)}"
        head.append(f"meta.{k}: {v}")
    q = res["indicators"]["quote"][0]
    ts = pd.to_datetime(res["timestamp"], unit="s", utc=True)
    tz = meta.get("exchangeTimezoneName") or NY
    df = pd.DataFrame({
        "utc": ts.strftime("%Y-%m-%d %H:%M:%S"),
        "new_york": ts.tz_convert(NY).strftime("%Y-%m-%d %H:%M:%S"),
        "pipeline date": ts.tz_convert(tz).tz_localize(None).normalize().strftime("%Y-%m-%d"),
        "open": q.get("open"), "high": q.get("high"), "low": q.get("low"),
        "close": q.get("close"), "volume": q.get("volume"),
    })
    return head, df.astype(object).where(df.notna(), "BLANK")


def main(argv):
    tickers = [t.strip().upper() for t in (argv[0] if argv and argv[0].strip() else "SPY").split(",") if t.strip()]
    rep = Report()
    for t in tickers[:10]:
        for ev in (True, False):
            head, df = probe(t, ev)
            title = f"{t} — {'as the pipeline asks (events=split)' if ev else 'without split events'}"
            rep.table(title, df, note=" · ".join(head), max_rows=30)
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
