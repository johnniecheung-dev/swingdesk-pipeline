"""page-only publish: new page files (docs/*.html) with the data already on the live website.

Copies data.json, watchlist_data.js, history/ and charts/ from the live site into docs/,
checks they are complete and from the same day, and lets the workflow publish docs/.
No BigQuery, no Yahoo, no recalculation. If anything is missing or inconsistent it stops
before writing a single file, so the live website stays as it is.

  python -m pipeline.page_only                (site address from GITHUB_REPOSITORY, or SITE_URL)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SITE_DIR = "docs"
WORKERS = 16
TRIES = 3
GROUPS = "history/groups.json"
MOMENTUM = "history/momentum.json"
MAX_MISSING_CHARTS = 0.05   # a few past tickers have no chart; more than this means the copy is not complete


def site_url():
    if os.environ.get("SITE_URL"):
        return os.environ["SITE_URL"].rstrip("/")
    owner, repo = os.environ["GITHUB_REPOSITORY"].split("/")
    return f"https://{owner.lower()}.github.io/{repo}"


def fetch(base, name, stamp, pause=2):
    """File text, or None if the site does not have it (404). Other errors are retried, then raised."""
    url = f"{base}/{urllib.parse.quote(name)}?v={stamp}"    # ?v= skips copies cached before the last publish
    for i in range(TRIES):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except OSError as e:
            err = e
        if i < TRIES - 1:
            time.sleep(pause * (i + 1))
    raise RuntimeError(f"could not download {name}: {err}")


def collect(base, pause=2):
    """Returns ({path: text}, summary). Raises RuntimeError if the live data is not complete."""
    stamp = int(time.time())
    files = {}

    def need(names):
        with ThreadPoolExecutor(WORKERS) as ex:
            got = dict(zip(names, ex.map(lambda n: fetch(base, n, stamp, pause), names)))
        missing = [n for n, t in got.items() if t is None]
        if missing:
            raise RuntimeError(f"missing on the live site: {', '.join(missing[:5])} ({len(missing)} files)")
        files.update(got)

    need(["data.json", "watchlist_data.js", "history/dates.json", "history/sectors.json"])
    breadth_day = json.loads(files["data.json"])["breadth"][-1]["date"]
    wl_day = json.loads(files["watchlist_data.js"].strip()[len("window.WL="):].rstrip(";"))["asof"]
    dates = json.loads(files["history/dates.json"])
    trend_day = json.loads(files["history/sectors.json"])["dates"][-1]
    if not (breadth_day == wl_day == dates["live"] == trend_day):
        raise RuntimeError(f"live files are from different days: breadth {breadth_day}, watchlist {wl_day}, "
                           f"history {dates['live']}, sectors {trend_day}")

    for name in (GROUPS, MOMENTUM):                         # optional: a nightly run may have left them out
        text = fetch(base, name, stamp, pause)
        if text is not None and json.loads(text)["asof"] == breadth_day:
            files[name] = text

    need([f"history/{d}.json" for d in dates["dates"]])
    tickers = set()
    for d in dates["dates"]:
        day = json.loads(files[f"history/{d}.json"])
        if day["asof"] != d:
            raise RuntimeError(f"history/{d}.json holds {day['asof']}")
        tickers.update(r["Ticker"] for r in day["rows"])

    names = [f"charts/{t}.json" for t in sorted(tickers)]
    with ThreadPoolExecutor(WORKERS) as ex:
        got = dict(zip(names, ex.map(lambda n: fetch(base, n, stamp, pause), names)))
    missing = [n for n, t in got.items() if t is None]
    if len(missing) > MAX_MISSING_CHARTS * len(names):
        raise RuntimeError(f"{len(missing)} of {len(names)} stock charts are missing on the live site")
    if MOMENTUM in files:                                   # charts of listed stocks that never were on the watchlist (optional)
        size = json.loads(files[MOMENTUM]).get("size") or {}
        extra = [f"charts/{r['t']}.json" for x in size.values() for r in x["lists"][-1]["rows"]]
        extra = sorted(set(extra) - set(names))
        with ThreadPoolExecutor(WORKERS) as ex:
            got.update(zip(extra, ex.map(lambda n: fetch(base, n, stamp, pause), extra)))
    for n, t in got.items():
        if t is not None:
            json.loads(t)
            files[n] = t
    return files, {"day": breadth_day, "days": len(dates["dates"]), "charts": len(names) - len(missing),
                   "missing": missing}


def main():
    base = site_url()
    try:
        files, s = collect(base)
        lines = [f"Copied the data already on the site (**{s['day']}**): "
                 f"{s['days']} days of history, {s['charts']} stock charts. Publishing it with the current page files; nothing was recalculated."]
        if s["missing"]:
            lines.append(f"No chart on the live site either for: {', '.join(n[7:-5] for n in s['missing'])}")
        for name, text in files.items():
            path = os.path.join(SITE_DIR, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        code = 0
    except Exception as e:
        lines, code = [f"**Stopped: {e}.** The website was not changed. Use site-only to rebuild it."], 1
    out = "\n\n".join(["## Page-only publish"] + lines)
    print(out)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(out + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
