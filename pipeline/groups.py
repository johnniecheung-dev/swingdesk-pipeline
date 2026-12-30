"""Group strength: how many stocks in each specialty group are really taking part, for the Sectors & Groups page.

  python -m pipeline.groups          read-only trial: prints the table, writes nothing
The nightly run calls refresh(); a problem here never stops the run (the page then hides the table).

Every listed stock counts, not only the watchlist. Per group, on the latest day and GROUP_COMPARE_DAYS earlier:
  1. % of stocks above their 20-day EMA          2. % above their 50-day average
  3. % with an RS line (close / SPY) above its 21-day EMA
  4. median 1-month (21 trading days) return minus SPY's, in points
Score = how many of the four pass: 1-3 at GROUP_PASS_PCT or more, 4 above 0.
Also the median RS rating (1-99, looks back over many months), shown for context and not part of the score.
"""
import json
import sys

import pandas as pd

from . import config as C
from .report import Report

FILE = "history/groups.json"
MONTH = 21
CHECKS = ["ema20", "sma50", "rsline"]


def query_sql(day):
    """Closes for about 9 months: enough for the 50-day average and settled EMAs on both days compared."""
    skip = ", ".join(f"'{t}'" for t in C.BREADTH_EXCLUDE if t != C.RS_LINE_BENCHMARK)
    return f"""
    SELECT m.ticker, m.date, m.close, m.rs_rating, cp.sector, TRIM(cp.specialty) AS specialty
    FROM `{C.PRICE_TABLE}` m
    LEFT JOIN (SELECT ticker, ANY_VALUE(sector) AS sector, ANY_VALUE(specialty) AS specialty,
                      LOGICAL_OR(COALESCE(delisted, FALSE)) AS delisted
               FROM `{C.PROFILE_TABLE}` GROUP BY ticker) cp ON m.ticker = cp.ticker
    WHERE m.date BETWEEN DATE_SUB(DATE '{day}', INTERVAL 270 DAY) AND DATE '{day}'
      AND m.close > 0
      AND (m.ticker = '{C.RS_LINE_BENCHMARK}'
           OR (cp.ticker IS NOT NULL AND NOT cp.delisted AND COALESCE(cp.sector, '') != 'Index'
               AND m.ticker NOT IN ({skip})))
    QUALIFY ROW_NUMBER() OVER (PARTITION BY m.ticker, m.date ORDER BY m.close) = 1"""


def _snapshot(px, back):
    """One row per stock, `back` trading days before the last one: the three checks and the return vs SPY."""
    spy = px[C.RS_LINE_BENCHMARK]
    ema20 = px.ewm(span=20, adjust=False).mean()
    sma50 = px.rolling(50, min_periods=50).mean()
    line = px.div(spy, axis=0)
    ema21 = line.ewm(span=21, adjust=False).mean()
    i = len(px) - 1 - back
    ret = (px.iloc[i] / px.iloc[i - MONTH] - 1) * 100
    s = pd.DataFrame({"close": px.iloc[i], "ma": sma50.iloc[i], "vs": ret - ret[C.RS_LINE_BENCHMARK],
                      "ema20": px.iloc[i] > ema20.iloc[i], "sma50": px.iloc[i] > sma50.iloc[i],
                      "rsline": line.iloc[i] > ema21.iloc[i]})
    ok = s[["close", "ma", "vs"]].notna().all(axis=1)
    return s[ok].drop(index=C.RS_LINE_BENCHMARK, errors="ignore")


def _measure(s):
    v = [int(round(100 * s[c].mean())) for c in CHECKS] + [round(float(s["vs"].median()), 1)]
    return v, sum(x >= C.GROUP_PASS_PCT for x in v[:3]) + int(v[3] > 0)      # rounded, so the score matches what is shown


def _order(r):
    """Default order of the table: score, then 1-month return vs SPY, then the three percentages added up."""
    return -r["score"], -r["now"][3], -sum(r["now"][:3]), r["name"]


def compute(df, day):
    """df: ticker, date, close, rs_rating, sector, specialty. Returns (json-ready dict, summary)."""
    day = pd.Timestamp(day)
    d = df.assign(date=pd.to_datetime(df["date"]), close=pd.to_numeric(df["close"], errors="coerce"))
    px = d.pivot(index="date", columns="ticker", values="close").sort_index().astype(float)
    if C.RS_LINE_BENCHMARK not in px:
        raise RuntimeError(f"no {C.RS_LINE_BENCHMARK} prices")
    px = px[px[C.RS_LINE_BENCHMARK].notna()]
    if px.empty or px.index[-1] != day:
        raise RuntimeError(f"latest {C.RS_LINE_BENCHMARK} bar is {px.index[-1].date() if len(px) else 'missing'}, not {day.date()}")
    if len(px) < 50 + C.GROUP_COMPARE_DAYS + 1:
        raise RuntimeError(f"only {len(px)} trading days of prices")
    px = px.loc[:, px.iloc[-1].notna()].ffill(limit=5)      # stocks with a bar on the day; short gaps bridged
    now, was = _snapshot(px, 0), _snapshot(px, C.GROUP_COMPARE_DAYS)
    both = now.index.intersection(was.index)                # the same stocks on both days
    now, was = now.loc[both], was.loc[both]
    info = d.drop_duplicates("ticker").set_index("ticker")
    group = info["specialty"].reindex(both)
    group = group[group.notna() & (group != "")]
    last = d[d["date"] == day].drop_duplicates("ticker").set_index("ticker")
    rs = pd.to_numeric(last["rs_rating"], errors="coerce").astype(float).reindex(both)    # none under a year of prices
    out, small = [], 0
    for name, g in group.groupby(group):
        t = g.index
        if len(t) < C.GROUP_MIN_STOCKS:
            small += 1
            continue
        a, score = _measure(now.loc[t])
        b, was_score = _measure(was.loc[t])
        rows = now.loc[t].sort_values("vs", ascending=False)
        med = rs.loc[t].median()
        sector = info["sector"].reindex(t).mode()
        out.append({"name": name, "sector": sector.iloc[0] if len(sector) else None, "n": len(t), "now": a, "was": b,
                    "score": score, "wasScore": was_score, "rs": None if pd.isna(med) else int(round(med)),
                    "stocks": [[k, round(float(r.vs), 1), int(r.ema20 and r.sma50 and r.rsline)]
                               for k, r in zip(rows.index, rows.itertuples())]})
    if not out:
        raise RuntimeError("no group has enough stocks")
    out.sort(key=_order)
    return ({"asof": f"{day:%Y-%m-%d}", "pass": C.GROUP_PASS_PCT, "back": C.GROUP_COMPARE_DAYS, "groups": out},
            {"stocks measured": len(both), "stocks without a specialty": int(len(both) - len(group)),
             "groups shown": len(out), f"groups under {C.GROUP_MIN_STOCKS} stocks (left out)": small,
             "leading": ", ".join(r["name"] for r in out if r["score"] == 4) or "none"})


def refresh(client, day):
    """({path: text}, report lines, problem or None). Never raises."""
    try:
        data, s = compute(client.query(query_sql(f"{pd.Timestamp(day):%Y-%m-%d}")).to_dataframe(), day)
        text = json.dumps(data, separators=(",", ":"), allow_nan=False)
        return {FILE: text}, [f"{k}: {v}" for k, v in s.items()], None
    except Exception as ex:
        msg = f"Group strength not updated, the page hides the table: {type(ex).__name__}: {str(ex)[:200]}"
        return {}, [msg], msg


def main():
    from google.cloud import bigquery
    client, rep = bigquery.Client(project=C.PROJECT), Report()
    day = client.query(f"""SELECT MAX(date) AS d FROM `{C.PRICE_TABLE}` WHERE ticker = '{C.RS_LINE_BENCHMARK}'
                           AND date >= DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)""").to_dataframe()["d"].iloc[0]
    data, s = compute(client.query(query_sql(day)).to_dataframe(), day)
    rep.section(f"Group strength {day} (read-only trial)", [f"{k}: {v}" for k, v in s.items()])
    rep.table("Groups", pd.DataFrame([{"score": g["score"], "was": g["wasScore"], "group": g["name"], "sector": g["sector"],
                                       "stocks": g["n"], "EMA20 %": g["now"][0], "SMA50 %": g["now"][1],
                                       "RS line %": g["now"][2], "1m vs SPY": g["now"][3], "RS": g["rs"]} for g in data["groups"]]), max_rows=200)
    rep.section("File size", [f"{len(json.dumps(data, separators=(',', ':'))) / 1024:.0f} KB"])
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main())
