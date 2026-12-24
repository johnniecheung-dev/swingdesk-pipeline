"""Trial run (read-only): report dates from SEC filings for stocks that historical_earnings still lacks.

  python -m pipeline.earnings_sec

Nothing is written. Only the holes found by earnings_coverage are filled, and never within APART days of a stored date.
US filers     the 8-K announcing results (item 2.02) that belongs to each 10-Q / 10-K; without one, the day the
              10-Q / 10-K was filed; and results 8-Ks that belong to no 10-Q / 10-K (late filers).
Foreign (6-K) 6-Ks have no item codes, so the text of each one filed inside a hole is read and scored; less certain.
Both ways are first tried on stocks with complete dates, to show how often they are right.
Log lines starting ESC hold the proposed rows (gzip + base64), so exactly what was reviewed can be written.
"""
import base64
import gzip
import html
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from . import config as C
from . import earnings_backfill as B
from . import earnings_coverage as E
from .report import Report

# SEC asks automated clients for a contact address: the repository secret SEC_CONTACT, never written in the code or printed.
HEADERS = {"User-Agent": f"report-date-check {os.environ.get('SEC_CONTACT', '').strip()}".strip(), "Accept-Encoding": "gzip, deflate"}
APART = 40                       # days: closer to a known report = the same report, or a preliminary notice
MAX_6K = 250                     # 6-Ks read per stock
FOREIGN_CHECK = ["ASML", "TSM", "NVO", "SAP", "SHEL", "AZN", "NVS", "BABA", "SONY", "TTE", "INFY", "SHOP", "SPOT", "ERIC"]
_lock, _last = threading.Lock(), [0.0]
NY = "America/New_York"


def get(url):
    """SEC allows 10 requests a second; this stays near 7."""
    for attempt in range(4):
        with _lock:
            time.sleep(max(0, _last[0] + 0.14 - time.time()))
            _last[0] = time.time()
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r
        except requests.RequestException as ex:
            err = ex
            time.sleep(3 * 2 ** attempt)
    raise RuntimeError(f"{url}: {err}")


def cik_map():
    return {v["ticker"]: int(v["cik_str"]) for v in get("https://www.sec.gov/files/company_tickers.json").json().values()}


def filings(cik):
    """Every filing since E.START: form, filed, event (day), accepted (New York time), items, url."""
    j = get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()
    parts = [j["filings"]["recent"]] + [
        get("https://data.sec.gov/submissions/" + f["name"]).json() for f in j["filings"].get("files", [])
        if pd.Timestamp(f["filingTo"]) >= E.START]
    d = pd.concat([pd.DataFrame({k: p[k] for k in ("form", "filingDate", "reportDate", "acceptanceDateTime", "items",
                                                   "accessionNumber", "primaryDocument")}) for p in parts], ignore_index=True)
    d = d.assign(filed=pd.to_datetime(d["filingDate"]), event=pd.to_datetime(d["reportDate"], errors="coerce"),
                 accepted=pd.to_datetime(d["acceptanceDateTime"], utc=True).dt.tz_convert(NY))
    d["url"] = [f"https://www.sec.gov/Archives/edgar/data/{cik}/{a.replace('-', '')}/{p}"
                for a, p in zip(d["accessionNumber"], d["primaryDocument"])]
    return d[d["filed"] >= E.START - pd.Timedelta(days=100)].sort_values("filed").reset_index(drop=True)


def us_reports(d):
    """[(day, source, url, accepted)] from 8-K item 2.02 and 10-Q / 10-K filings."""
    k = d[d["form"].eq("8-K") & d["items"].fillna("").str.contains("2.02", regex=False)].copy()
    ok = (k["filed"] - k["event"]).dt.days.between(0, 4)
    k["day"] = k["event"].where(ok, k["filed"])
    per = d[d["form"].isin(["10-Q", "10-K", "10-QT", "10-KT"])]
    out, prev, used = [], pd.Timestamp("1900-01-01"), set()
    for p in per.itertuples():
        x = k[(k["day"] > max(prev, p.filed - pd.Timedelta(days=60))) & (k["day"] <= p.filed + pd.Timedelta(days=1))]
        if len(x):
            r = x.iloc[-1]
            used.add(r["day"])
            out.append((r["day"], "8-K", r["url"], r["accepted"]))
        elif p.filed != prev:
            out.append((p.filed, "10-Q/10-K", p.url, p.accepted))
        prev = max(prev, p.filed)
    for r in k.itertuples():
        if all(abs((r.day - o[0]).days) >= 45 for o in out):
            out.append((r.day, "8-K alone", r.url, r.accepted))
    return sorted(out, key=lambda o: o[0])


PERIOD = r"(?:first|second|third|fourth|1st|2nd|3rd|4th)[- ](?:quarter|half)|\b[1-4]q\s?-?\s?(?:20)?\d\d|\bq[1-4]\b|\bh[12]\b|half[- ]year(?:ly)?|" \
         r"interim|full[- ]year|year[- ]end|annual|(?:three|six|nine|twelve)[- ]months?|quarterly"
RESULT = re.compile(rf"(?:{PERIOD})[^.]{{0,70}}(?:results|earnings|financial (?:report|statements|information))|"
                    rf"(?:results|earnings|financial (?:report|statements|information))[^.]{{0,50}}(?:{PERIOD})", re.I)
FIGURES = re.compile(r"net (?:income|profit|loss|earnings|sales|revenue)|revenues?\b|ebitda|operating (?:income|profit)|profit (?:before|after) tax", re.I)
NOTICE = re.compile(r"(?:will|to|plans to|expects to) (?:report|release|announce|publish|disclose|host|hold|webcast)|save the date|"
                    r"notice of (?:the )?(?:annual|extraordinary|board)|transactions? in own shares|buy-?back|voting rights|director/pdmr|"
                    r"monthly return|dividend declaration", re.I)


def score_text(raw):
    """0 = not a results announcement; higher = surer."""
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))
    k = t.lower().find("form 40-f")                    # skip the cover page's standard wording
    body = t[k + 9 if 0 <= k < 5000 else 0:][:5000]
    head = body[:1800]
    if not RESULT.search(body):
        return 0
    s = (3 if RESULT.search(head) else 1) + min(3, len(FIGURES.findall(body)) // 2)
    return max(0, s - (3 if NOTICE.search(head) else 0))


def foreign_reports(d, spans, read, step):
    """The likeliest results 6-Ks filed inside spans [(from, to)], at least two thirds of a period apart."""
    x = d[d["form"].eq("6-K")]
    x = x[[any(a < f < b for a, b in spans) for f in x["filed"]]]
    if len(x) > MAX_6K:                                # daily filers: keep the months in which results are normally given
        x = x[x["filed"].dt.month.isin([1, 2, 3, 4, 5, 7, 8, 10, 11])].tail(MAX_6K)
    got = [(score_text(read(r.url) or ""), r) for r in x.itertuples()]
    out = []
    for s, r in sorted((g for g in got if g[0] >= 4), key=lambda g: (-g[0], g[1].filed)):
        if all(abs((r.filed - o[0]).days) >= step * 0.6 for o in out):
            out.append((r.filed, "6-K", r.url, r.accepted))
    return sorted(out, key=lambda o: o[0])


def fill(found, spans, stored):
    """The found reports that lie inside a hole and well away from every stored date."""
    out = []
    for o in found:
        if any(a < o[0] < b for a, b in spans) and all(abs((o[0] - s).days) >= APART for s in stored) \
                and all(abs((o[0] - x[0]).days) >= APART for x in out):
            out.append(o)
    return out


def read_page(url):
    r = get(url)
    return r.text[:400_000] if r is not None and not url.lower().endswith((".pdf", ".xml")) else ""


def one_stock(t, cik, spans, stored, step, today, fil=filings, read=read_page):
    """(proposed rows, note)"""
    try:
        d = fil(cik)
        d = d[d["filed"] <= today]
        us = us_reports(d)
        rows = fill(us, spans, stored)
        left = [(a, b) for a, b in spans if not any(a < o[0] < b for o in us)]
        if left and d["form"].eq("6-K").any():
            rows += fill(foreign_reports(d, left, read, step), left, list(stored) + [o[0] for o in rows])
        forms = set(d["form"])
        return rows, "" if rows else ("no filings since 2020" if d.empty else "6-Ks, none looked like results" if "6-K" in forms
                                      else "no results filing inside the holes")
    except Exception as ex:
        return [], f"{type(ex).__name__}: {str(ex)[:120]}"


def accuracy(found, stored, a, b):
    """(found and stored within 1 day, 2–5 days, stored but not found, found but not stored)"""
    f, s = [o[0] for o in found if a < o[0] < b], [x for x in stored if a < x < b]
    near = [min((abs((x - y).days) for y in f), default=999) for x in s]
    return (sum(n <= 1 for n in near), sum(1 < n <= 5 for n in near), sum(n > 5 for n in near),
            sum(min((abs((y - x).days) for x in s), default=999) > 5 for y in f))


def main(argv, ciks=cik_map, fil=filings, read=read_page):
    from google.cloud import bigquery
    rep = Report()
    if ciks is cik_map and "@" not in HEADERS["User-Agent"]:
        rep.error("The repository secret SEC_CONTACT (an email address) is not set; SEC refuses requests without one.")
        return 1
    client = bigquery.Client(project=C.PROJECT)
    today = pd.Timestamp.now(tz=NY).tz_localize(None).normalize()
    prof_all, earn, bars = E.load(client, today)
    prof = E.listed(prof_all)
    cov = E.classify(prof, bars, earn, today)
    short = cov[cov["group"].isin(E.GROUPS[:4]) & ~cov["ticker"].isin(B.NO_REPORTS)]
    dates = {t: sorted(set(x)) for t, x in earn.dropna(subset=["ticker", "ed"]).groupby("ticker")["ed"]}
    cik = ciks()
    spans = {r.ticker: [tuple(pd.Timestamp(v) for v in h.split(" to ")) for h in r.holes.split("; ")] for r in short.itertuples()}

    # ── how good are the two ways? ──
    full = cov[(cov["group"] == "complete") & cov["ticker"].isin(cik)]
    a, checks = today - pd.Timedelta(days=730), []

    def check(t):
        try:
            d = fil(cik[t])
            if d["form"].isin(["10-Q"]).any():
                return "US filings", t, accuracy(us_reports(d), dates[t], a, today)
            if t in FOREIGN_CHECK:
                return "6-K text", t, accuracy(foreign_reports(d, [(a, today)], read, E.QUARTER), dates[t], a, today)
        except Exception as ex:
            print(f"   check {t}: {type(ex).__name__}: {str(ex)[:120]}")
        return None
    pick = random.Random(5).sample(sorted(full["ticker"]), min(60, len(full))) + [t for t in FOREIGN_CHECK if t in cik and t in dates]
    with ThreadPoolExecutor(6) as ex:
        checks = [c for c in ex.map(check, dict.fromkeys(pick)) if c]
        # ── the stocks with holes ──
        todo = list(short["ticker"])
        res = list(ex.map(lambda r: one_stock(r.ticker, cik[r.ticker], spans[r.ticker], dates.get(r.ticker, []),
                                              182 if r.twice_a_year else E.QUARTER, today, fil, read)
                          if r.ticker in cik else ([], "not in the SEC's ticker list"), short.itertuples()))
    new = pd.DataFrame([{"ticker": t, "ed": o[0], "source": o[1], "url": o[2], "accepted": o[3]} for t, (rows, _) in zip(todo, res)
                        for o in rows], columns=["ticker", "ed", "source", "url", "accepted"])
    note = {t: n for t, (_, n) in zip(todo, res)}

    acc = pd.DataFrame([{"way": w, "stocks": len(x), "within 1 day": sum(c[2][0] for c in x), "2–5 days off": sum(c[2][1] for c in x),
                         "missed": sum(c[2][2] for c in x), "extra": sum(c[2][3] for c in x)}
                        for w in ("US filings", "6-K text") for x in [[c for c in checks if c[0] == w]]])
    after = E.classify(prof, bars, pd.concat([earn[["ticker", "ed"]], new[["ticker", "ed"]]]), today)
    m = short[["ticker", "group", "company"]].merge(after[["ticker", "group", "holes", "dollars_m"]], on="ticker", suffixes=("", "_after"))
    rep.section("Report dates from SEC filings (trial, nothing written)", [
        f"{len(short):,} stocks still have holes; {len(new):,} dates found for {new['ticker'].nunique():,} of them: "
        + ", ".join(f"{n:,} from {s}" for s, n in new["source"].value_counts().items()) + ".",
        f"Fully fixed: {int((m['group_after'] == 'complete').sum()):,} stocks."])
    rep.table("Check on stocks with complete dates, last 2 years", acc)
    bad = [f"{c[1]} ({c[0]}): {c[2]}" for c in checks if c[2][2] + c[2][3] > 1]
    rep.section("Checks that disagree by more than one report (within 1 day, 2–5 days, missed, extra)", ["; ".join(bad) or "None."])
    rep.table("Before and after (stocks)", pd.crosstab(m["group"], m["group_after"]).reset_index())
    left = m[m["group_after"] != "complete"].assign(why=lambda x: x["ticker"].map(note)).sort_values("dollars_m", ascending=False)
    rep.table(f"Still short ({len(left)}), most traded first",
              left[["ticker", "group_after", "dollars_m", "why", "holes"]].assign(holes=left["holes"].str[-110:]), max_rows=330)
    rep.write()
    b = base64.b64encode(gzip.compress(new.assign(accepted=new["accepted"].astype(str)).to_csv(index=False).encode())).decode()
    for k in range(0, len(b), 4000):
        print("ESC " + b[k:k + 4000])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
