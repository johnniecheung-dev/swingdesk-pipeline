"""Momentum 50: the 50 strongest stocks by RS, picked once a month and followed from then on.

  python -m pipeline.momentum          trial: shows the lists and results; nothing is saved or published
  python -m pipeline.momentum repick   picks the newest list again and replaces it; refused once its trading has started
The nightly run calls refresh(), which saves a new list when a month has ended and writes history/momentum.json.

A live record of the KEEP rotation in rotation_test.py (same ranking, same arithmetic), for 50 stocks and for the
first 30 of the same list:
  pick         close of the last trading day of a month
  trade        open of the next trading day: sell what dropped off, buy what is new, bring every holding back to
               an equal share
  left out     besides what rotation_test.py leaves out: stocks that hardly move, mostly takeovers (STUCK there)
  costs        0.2% of everything bought or sold
  SPY and QQQ  bought at the same first open, price only, no costs
Prices are not dividend-adjusted. A stock that stops trading is sold at its last close at the next change.

Each list is one partition of the table momentum_picks, written only if that partition is empty, so a saved list
never changes (repick is the one exception). Results are worked out again every night from the lists and the stored prices.
"Late" = saved after the day it should have been bought, still using only what was known on the pick day.
"""
import json
import sys

import pandas as pd

from . import config as C
from . import history
from . import rotation_test as R
from .report import Report

TABLE = f"{C.PROJECT}.{C.DATASET}.momentum_picks"
FILE = "history/momentum.json"
SIZES = (50, 30)
MIN_RATED = 0.90            # of the stocks rated the day before; below this the pick day is not fully loaded
COLUMNS = ["pick_day", "rank", "ticker", "rs", "rs_3m", "dollar_vol_20d", "late"]


# ── calendar ─────────────────────────────────────────────────────────────
def good_friday(year):
    from dateutil.easter import easter
    return pd.Timestamp(easter(year)) - pd.Timedelta(days=2)


def last_of_month(day):
    """No trading day is left in this month. Good Friday and Memorial Day are the only holidays that can matter."""
    left = pd.bdate_range(day + pd.Timedelta(days=1), day + pd.offsets.MonthEnd(0))
    return not [d for d in left if d != good_friday(d.year) and not (d.month == 5 and d.day >= 25 and d.weekday() == 0)]


def pick_days(cal):
    """The last trading day of each finished month, from the first list on."""
    cal = cal[cal >= pd.Timestamp(C.M50_FIRST_PICK_DAY)]
    return [d for i, d in enumerate(cal)
            if (cal[i + 1].month != d.month if i + 1 < len(cal) else last_of_month(d))]


# ── picking ──────────────────────────────────────────────────────────────
def pick(client, day, sector, today):
    """The list for one pick day. Nothing after that day is read."""
    since = day - pd.Timedelta(days=70)
    m = R.build(client.query(R.sql(f"{since:%Y-%m-%d}", f"{day:%Y-%m-%d}")).to_dataframe())
    cal = m["close"].index
    if cal[-1] != day:
        raise RuntimeError(f"no {C.REFERENCE_TICKER} price for {day.date()}")
    rated = m["rs_rating"].notna().sum(axis=1)
    if rated.iloc[-1] < MIN_RATED * rated.iloc[-2]:
        raise RuntimeError(f"only {rated.iloc[-1]:,} stocks have an RS rating on {day.date()}, {rated.iloc[-2]:,} the day before")
    d = R.candidates(m, len(cal) - 1, None, sector, R.not_stocks(m["close"].columns, sector))
    d = R.not_stuck(d)
    d = d.loc[R.weights(d, "ORIGINAL", max(SIZES)).index]
    if len(d) < max(SIZES):
        raise RuntimeError(f"only {len(d)} stocks qualify on {day.date()}")
    return pd.DataFrame({"pick_day": day, "rank": range(1, len(d) + 1), "ticker": list(d.index), "rs": d["rs"].values,
                         "rs_3m": d["rs3"].values, "dollar_vol_20d": d["dv"].values, "late": bool(today > day)})


def read(client):
    from google.api_core.exceptions import NotFound
    try:
        t = client.query(f"SELECT {', '.join(COLUMNS)} FROM `{TABLE}` ORDER BY pick_day, rank").to_dataframe()
    except NotFound:
        return pd.DataFrame(columns=COLUMNS)
    t["pick_day"] = pd.to_datetime(t["pick_day"])
    for day, g in t.groupby("pick_day"):
        if list(g["rank"]) != list(range(1, max(SIZES) + 1)) or g["ticker"].duplicated().any():
            raise RuntimeError(f"the saved list of {day.date()} is not {max(SIZES)} different stocks")
    return t


def save(client, t, replace=False):
    """One new list. BigQuery refuses it if that day already has one, unless it is being replaced."""
    from google.cloud import bigquery
    f = bigquery.SchemaField
    schema = [f("pick_day", "DATE", "REQUIRED"), f("rank", "INT64", "REQUIRED"), f("ticker", "STRING", "REQUIRED"),
              f("rs", "FLOAT64"), f("rs_3m", "FLOAT64"), f("dollar_vol_20d", "FLOAT64"), f("late", "BOOL")]
    table = bigquery.Table(TABLE, schema=schema)
    table.time_partitioning = bigquery.TimePartitioning(field="pick_day")
    client.create_table(table, exists_ok=True)
    day = t["pick_day"].iloc[0]
    client.load_table_from_dataframe(t.assign(pick_day=t["pick_day"].dt.date), f"{TABLE}${day:%Y%m%d}",
                                     job_config=bigquery.LoadJobConfig(write_disposition="WRITE_TRUNCATE" if replace else "WRITE_EMPTY", schema=schema)).result()


def first_open(pick_day):
    """New York time at which trading of a list starts, at the earliest."""
    d = pick_day + pd.offsets.BDay(1)
    return (d + pd.offsets.BDay(1) if (d.month, d.day) == (1, 1) else d) + pd.Timedelta(hours=9, minutes=30)


def repick(client, now):
    """Replaces the newest list by today's rules, only before its first open. now: New York time. Returns report lines."""
    picks = read(client)
    if picks.empty:
        raise RuntimeError("no list has been saved yet")
    day = picks["pick_day"].max()
    latest = pd.Timestamp(client.query(f"""SELECT MAX(date) AS d FROM `{C.PRICE_TABLE}` WHERE ticker = '{C.REFERENCE_TICKER}'
        AND date >= DATE '{day:%Y-%m-%d}'""").to_dataframe()["d"].iloc[0])
    if latest != day or now >= first_open(day):
        raise RuntimeError(f"trading of the list picked on {day.date()} has started, so it can't be replaced")
    sector = client.query(R.PROFILE_SQL).to_dataframe().set_index("ticker")["sector"].dropna().to_dict()
    old, new = list(picks.loc[picks["pick_day"] == day, "ticker"]), pick(client, day, sector, day)
    if list(new["ticker"]) == old:
        return [f"The list picked on {day.date()} stays the same."]
    save(client, new, replace=True)
    saved = read(client)
    if list(saved.loc[saved["pick_day"] == day, "ticker"]) != list(new["ticker"]):
        raise RuntimeError("the new list could not be read back")
    return [f"The list picked on {day.date()} was replaced before its first open.",
            f"Out: {', '.join(t for t in old if t not in set(new['ticker'])) or 'none'}",
            f"In: {', '.join(t for t in new['ticker'] if t not in old) or 'none'}", f"List: {', '.join(new['ticker'])}"]


# ── results ──────────────────────────────────────────────────────────────
def num(v, d=2):
    return None if pd.isna(v) else round(float(v), d)


def results(lists, m, size):
    """Everything the page shows for one list size. lists: [(pick day, tickers in rank order)]."""
    cal, close = m["close"].index, m["close"].ffill()
    pos = [cal.get_loc(d) for d, _ in lists]
    end = [*pos[1:], len(cal) - 1]
    plan = [(r, r + 1, b, pd.Index(names[:size])) for r, b, (_, names) in zip(pos, end, lists) if r + 1 < len(cal)]
    eq, held = R.keep_equity(m, plan, top_n=size) if plan else (pd.Series([1.0], index=[cal[pos[0]]]), [])

    bench = {}
    for t in ("QQQ", C.REFERENCE_TICKER):
        s = close[t].iloc[pos[0]:] / (m["open"][t].iloc[pos[0] + 1] if plan else close[t].iloc[pos[0]])
        s.iloc[0] = 1.0
        bench[t] = s
    out, months, before = [], [], []
    for i, (day, names) in enumerate(lists):
        names, r, b = names[:size], pos[i], end[i]
        bought = i < len(plan)
        share = held[i]["share"] if bought else held[i - 1]["share"] if i else pd.Series(dtype=float)
        op = m["open"].iloc[r + 1] if bought else pd.Series(dtype=float)
        last = close.iloc[b]
        out.append({"picked": f"{day:%Y-%m-%d}", "bought": f"{cal[r + 1]:%Y-%m-%d}" if bought else None,
                    "to": f"{cal[b]:%Y-%m-%d}",
                    "rows": [{"t": t, "new": t not in before, "open": num(op.get(t)), "last": num(last.get(t)),
                              "ret": num((last.get(t) / op.get(t) - 1) * 100) if t in op and op[t] > 0 else None,
                              "share": num(share.get(t) * 100) if t in share else None} for t in names],
                    "dropped": [t for t in before if t not in names]})
        if bought:
            change = lambda s: num((s[cal[b]] / s[cal[r]] - 1) * 100)
            months.append({"m": f"{cal[r + 1]:%Y-%m}", "ret": change(eq), "qqq": change(bench["QQQ"]),
                           "spy": change(bench[C.REFERENCE_TICKER]), "part": bool(i == len(lists) - 1)})
        before = names
    return {"lists": out, "months": months, "worst": num(R.drawdown(eq)[0] * 100),
            "eq": [num(v * 100) for v in eq], "qqq": [num(v * 100) for v in bench["QQQ"]],
            "spy": [num(v * 100) for v in bench[C.REFERENCE_TICKER]]}


def site_data(client, picks, day, on_watchlist=(), caps=None):
    """caps: {ticker: (market cap, day it is from)}, each stock's latest figure."""
    lists = [(d, list(g.sort_values("rank")["ticker"])) for d, g in picks.groupby("pick_day")]
    names = sorted({t for _, x in lists for t in x})
    first = lists[0][0]
    quoted = ", ".join("'" + t.replace("'", "") + "'" for t in [*names, "QQQ", C.REFERENCE_TICKER])
    p = client.query(f"""SELECT ticker, date, ANY_VALUE(open) AS open, ANY_VALUE(close) AS close
        FROM `{C.PRICE_TABLE}` WHERE date BETWEEN DATE '{first:%Y-%m-%d}' AND DATE '{day:%Y-%m-%d}' AND close > 0
          AND ticker IN ({quoted}) GROUP BY ticker, date""").to_dataframe()
    p["date"] = pd.to_datetime(p["date"])
    cal = pd.DatetimeIndex(sorted(p.loc[p["ticker"] == C.REFERENCE_TICKER, "date"].unique()))
    m = {c: p.assign(**{c: pd.to_numeric(p[c], errors="coerce").astype(float)}).pivot(index="date", columns="ticker", values=c)
             .reindex(index=cal, columns=[*names, "QQQ", C.REFERENCE_TICKER]) for c in ("open", "close")}
    m["open"] = m["open"].where(m["open"] > 0)
    about = client.query(f"""SELECT ticker, ANY_VALUE(company_name) AS name, ANY_VALUE(industry) AS industry,
               TRIM(ANY_VALUE(specialty)) AS specialty
        FROM `{C.PROFILE_TABLE}` GROUP BY ticker""").to_dataframe().set_index("ticker")
    text = lambda t, c: about[c].get(t) if t in about.index and pd.notna(about[c].get(t)) else ""
    rs = {f"{d:%Y-%m-%d}": [num(v, 0) for v in g.sort_values("rank")["rs"]] for d, g in picks.groupby("pick_day")}
    jumps = (m["close"].ffill().pct_change(fill_method=None).iloc[1:] + 1)[names]
    held_jump = sorted(t for t in names if ((jumps[t] >= C.SPLIT_JUMP_UP) | (jumps[t] <= C.SPLIT_JUMP_DOWN)).any())
    return {"asof": f"{cal[-1]:%Y-%m-%d}", "days": [f"{d:%Y-%m-%d}" for d in cal], "rs": rs,
            "late": [f"{d:%Y-%m-%d}" for d, g in picks.groupby("pick_day") if g["late"].any()],
            "about": {t: [text(t, "name"), text(t, "industry"), text(t, "specialty")] for t in names},
            "caps": {t: caps[t][0] for t in names if caps and t in caps},
            "watchlist": sorted(set(names) & set(on_watchlist)),
            "size": {str(n): results(lists, m, n) for n in SIZES}}, held_jump


def update(client, day, on_watchlist=(), caps=None, write=False, trial=False):
    """(page data or None, report lines, problem or None)."""
    day, lines, problem = pd.Timestamp(day).normalize(), [], None
    picks = read(client)
    if write or trial:
        cal = pd.DatetimeIndex(pd.to_datetime(client.query(f"""SELECT DISTINCT date FROM `{C.PRICE_TABLE}`
            WHERE ticker = '{C.REFERENCE_TICKER}' AND date BETWEEN DATE '{C.M50_FIRST_PICK_DAY}' AND DATE '{day:%Y-%m-%d}'
            ORDER BY date""").to_dataframe()["date"]))
        missing = [d for d in pick_days(cal) if d not in set(picks["pick_day"])]
        try:
            sector = client.query(R.PROFILE_SQL).to_dataframe().set_index("ticker")["sector"].dropna().to_dict() if missing else {}
            for d in missing:
                new = pick(client, d, sector, day)
                if write:
                    save(client, new)
                picks = pd.concat([picks, new], ignore_index=True) if len(picks) else new
                lines.append(f"{'New list saved' if write else 'New list (not saved)'}: picked on {d.date()}"
                             f"{', late' if new['late'].any() else ''}: {', '.join(new['ticker'])}")
        except Exception as ex:                                  # the lists already saved are still shown
            problem = f"Momentum 50: no new list yet: {type(ex).__name__}: {str(ex)[:200]}"
            lines.append(problem)
    if picks.empty:
        return None, lines + ["No list yet."], problem
    data, jumps = site_data(client, picks, day, on_watchlist, caps)
    for n in SIZES:
        s = data["size"][str(n)]
        lines.append(f"Top {n} since the start: {s['eq'][-1] - 100:+.1f}%, QQQ {s['qqq'][-1] - 100:+.1f}%, "
                     f"SPY {s['spy'][-1] - 100:+.1f}%; worst fall {s['worst']:.1f}%.")
    if jumps:
        lines.append(f"Very big one-day moves, check for splits: {', '.join(jumps)}")
    return data, lines, problem


def refresh(client, day, on_watchlist=(), caps=None, write=True):
    """({path: text}, report lines, problem or None). Never raises."""
    try:
        data, lines, problem = update(client, day, on_watchlist, caps, write)
        return ({FILE: json.dumps(data, separators=(",", ":"), allow_nan=False)} if data else {}), lines, problem
    except Exception as ex:
        msg = f"Momentum 50 not updated, the page says so: {type(ex).__name__}: {str(ex)[:200]}"
        return {}, [msg], msg


def charts(m_files, have, series, prices, day):
    """Charts for stocks on the newest list that never were on the watchlist, so every name on the page opens one.
    have: the files already made; series: {ticker: indicators} already worked out; prices: history.query_prices.
    Returns ({path: text}, report lines, problem or None). Never raises."""
    try:
        if FILE not in m_files:
            return {}, [], None
        names = {r["t"] for r in json.loads(m_files[FILE])["size"][str(max(SIZES))]["lists"][-1]["rows"]}
        want = {t for t in names if f"charts/{t}.json" not in have}
        if want - set(series) and prices is not None:
            series = {**series, **history.compute_all(prices, day, only=want)[1]}
        files = {f"charts/{t}.json": json.dumps(history.chart_for(series[t], day), separators=(",", ":"), allow_nan=False)
                 for t in sorted(want) if t in series}
        none = sorted(t for t in want if t not in series)
        return files, ([f"{len(files)} extra stock charts."] if files else []) + \
            ([f"Too little price history for a chart: {', '.join(none)}"] if none else []), None
    except Exception as ex:
        msg = f"Momentum 50: extra stock charts not made: {type(ex).__name__}: {str(ex)[:200]}"
        return {}, [msg], msg


def main(argv=()):
    from google.cloud import bigquery
    client, rep = bigquery.Client(project=C.PROJECT), Report()
    if list(argv) == ["repick"]:
        try:
            rep.section("Momentum 50: newest list picked again",
                        repick(client, pd.Timestamp.now(tz="America/New_York").tz_localize(None)))
            return 0
        except Exception as ex:
            rep.error(f"Nothing was replaced or published: {type(ex).__name__}: {str(ex)[:200]}")
            return 1
        finally:
            rep.write()
    day = client.query(f"""SELECT MAX(date) AS d FROM `{C.PRICE_TABLE}` WHERE ticker = '{C.REFERENCE_TICKER}'
                           AND date >= DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)""").to_dataframe()["d"].iloc[0]
    data, lines, problem = update(client, day, trial=True)
    rep.section(f"Momentum 50, {day} (trial, nothing saved)", lines)
    if data:
        x = data["size"][str(max(SIZES))]["lists"][-1]
        rep.table(f"Picked on {x['picked']}", pd.DataFrame([{"#": i + 1, "ticker": r["t"], "RS": data["rs"][x["picked"]][i],
                  "name": data["about"][r["t"]][0], "industry": data["about"][r["t"]][1], "group": data["about"][r["t"]][2], "last": r["last"],
                  "return %": r["ret"]} for i, r in enumerate(x["rows"])]))
        rep.section("File size", [f"{len(json.dumps(data, separators=(',', ':'))) / 1024:.0f} KB"])
    if problem:
        rep.error(problem)
    rep.write()
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
