"""Read-only study: delayed EP (DEP), a breakout from a tight base after a big gap on huge volume.

  python -m pipeline.dep_study [YEARS] [END]     YEARS of signals (default 1); END = last signal day
                                                 (blank = today). Nothing is written anywhere.
  python -m pipeline.dep_study YEARS END charts  also prints the DEP3 chart data (gzip + base64) to the log

All numbers below were fixed BEFORE the study was run (2026-12-24). Do not tune them on the same data.

Gap day (every stock in company_profile, not only the watchlist):
  open 10% to 200% above the previous close; close also ≥ 10% above it; volume ≥ 3 × its prior 50-day
  average; close ≥ $5; at least $20M traded that day.

Base, checked at each close from 5 to 30 trading days after the gap day (until the next gap day):
  held   no close since the gap day has given back more than half of the gap
         (gap = previous close → gap-day open), and today's close ≥ EMA20
  alive  5-day average daily range ≥ 1.5% of price (leaves out takeover targets pinned at the bid)
  tight  5-day high − low ≤ 2.5 × the 50-day ATR
  dry    5-day average volume ≤ 40% of the gap day's volume

Entries, each the FIRST trigger per gap only (a second try after a failed breakout is not tested):
  DEP     held + alive + tight + dry; buy-stop next day at the 5-day high (or the open, if above)
  DEP-V   the same base yesterday, then a close above its 5-day high on volume ≥ 1.5 × the base's
          5-day average; buy the next open
  DEP2    owner's change (2026-12-24, after reviewing 12 months of DEP-V charts, so those 12 months are
          not an independent test of it): the same base yesterday, then a close above the highest CLOSE
          of its 5 days on volume above their average; buy the next open
  DEP3    owner's second change (2026-12-24, same caveat): the DEP2 signal, with
          - the signal close at most 10% above the gap-day close (further up it is a running EP, not delayed)
          - no entry within 10 trading days of a report (entry day to report day), or on a signal-day report
          - the signal bar's low as the stop
          - everything sold at the last close before a report, whether or not the stop or trail was hit
          - one more try, on a new signal, after the first was stopped out
          A signal that a rule turns down does not use up a try. No report date known = traded, but marked.
          Measured with exit B only. The variants in VARIANTS each leave one of these rules out.
  LOOSE   yardstick: held + alive only, same buy-stop. Shows whether tight + dry add anything
  EP      yardstick: buy the open of the day after the gap day (daily bars can't test an entry on
          the gap day itself)
Stop: the base's 5-day low; for EP the gap-day low. Exits A and B are those of lp_design:
  A  stop, else the close on the 20th day     B  stop until +1R, then also a close below EMA10; max 60 days
Before costs and slippage.

Pass bar (fixed in advance): with exit B, DEP has ≥ 30 finished trades, a positive average R that stays
positive without its best 3 trades, and a higher average R than both LOOSE and EP.
"""
import sys

import numpy as np
import pandas as pd

from . import config as C
from . import history as H
from . import watchlist as W
from .lp_design import MIN_RISK_PCT, _f, run_exits
from .report import Report

DESIGNS = ["DEP", "DEP-V", "DEP2", "LOOSE", "EP"]
PLANS = ["A", "B"]
ALL_RULES = dict(ext=0.10, block=10, sell=True, tries=2, bar_stop=True)
VARIANTS = {"DEP3": ALL_RULES,
            "DEP3, 5-day-low stop": {**ALL_RULES, "bar_stop": False},
            "DEP3, no re-entry": {**ALL_RULES, "tries": 1},
            "DEP3, no 10% limit": {**ALL_RULES, "ext": np.inf},
            "DEP3, no earnings rules": {**ALL_RULES, "block": 0, "sell": False}}
KNOWN_DAYS = 100                    # calendar days ahead in which a report date is expected to be known
GAP_MIN, GAP_MAX = 0.10, 2.00
GAP_VOL = 3.0
MIN_PRICE = 5.0
MIN_GAP_DOLLARS = 20e6
FIRST_BAR, LAST_BAR = 5, 30
HOLD_FRAC = 0.5
MIN_RANGE_PCT = 1.5
TIGHT_ATR = 2.5
DRY_FRAC = 0.40
BREAK_VOL = 1.5
MIN_TRADES = 30


def gap_days(d):
    """True on gap days. d needs open, close, volume, sorted by date."""
    prev = d["close"].shift(1)
    vavg = d["volume"].shift(1).rolling(50, min_periods=50).mean()
    gap = d["open"] / prev - 1
    return ((gap >= GAP_MIN) & (gap <= GAP_MAX) & (d["close"] >= prev * (1 + GAP_MIN))
            & (d["volume"] >= GAP_VOL * vavg) & (vavg > 0) & (d["close"] >= MIN_PRICE)
            & (d["close"] * d["volume"] >= MIN_GAP_DOLLARS)).to_numpy(bool)


def ticker_rows(cd, ticker, first_day, last_day, spy, reports=None):
    """(trades, gaps) of one ticker. A trade's 'date' is its signal day (the close before the entry).
    reports: the ticker's report dates, sorted (None = none known)."""
    p = {k: cd[n].to_numpy(float) for k, n in
         dict(o="open", h="high", l="low", c="close", v="volume", e10="EMA10", e20="EMA20").items()}
    o, h, l, c, v = (p[k] for k in "ohlcv")
    hi5 = cd["high"].rolling(5).max().to_numpy(float)
    lo5 = cd["low"].rolling(5).min().to_numpy(float)
    hc5 = cd["close"].rolling(5).max().to_numpy(float)
    v5 = cd["volume"].rolling(5).mean().to_numpy(float)
    rng5 = ((cd["high"] - cd["low"]) / cd["close"] * 100).rolling(5).mean().to_numpy(float)
    atr50 = cd["TR"].rolling(50, min_periods=50).mean().to_numpy(float)
    rs, wl, dates = cd[W.RS_COL].to_numpy(float), cd["qualified"].to_numpy(bool), cd["date"]
    n = len(cd)
    in_range = ((dates >= first_day) & (dates <= last_day)).to_numpy(bool)
    trades, gaps, blocked = [], [], []
    g_idx = np.flatnonzero(gap_days(cd))
    days = dates.to_numpy("datetime64[D]")
    reports = np.array([] if reports is None else reports, dtype="datetime64[D]")
    # bar of each report = first bar on or after its date; past the last bar, counted on in weekdays
    rep_bar = np.searchsorted(days, reports)
    late = rep_bar == n
    if late.any():
        rep_bar[late] = n + np.busday_count(days[-1] + np.timedelta64(1, "D"), reports[late])

    def add(design, g, i, e, s):
        """Signal on bar i, entry on bar i+1 at e, stop s. False = no trade."""
        if not (in_range[i] and np.isfinite(e) and np.isfinite(s) and 0 < s < e):
            return False
        j = i + 1
        r = {"design": design, "ticker": ticker, "gap_date": dates.iat[g].date(),
             "before_gap": dates.iat[g - 1].date(), "date": dates.iat[i].date(),
             "bars": j - g, "gap_pct": (o[g] / c[g - 1] - 1) * 100, "entry": e, "stop": s,
             "risk_pct": (e - s) / e * 100, "rs": rs[i], "on_list": bool(wl[i])}
        r.update(run_exits(p, j, e, s))
        k = r["A_days"]
        r["spy_pct"] = np.nan
        if np.isfinite(k):
            d0, d1 = dates.iat[j], dates.iat[j + int(k) - 1]
            if d0 in spy.index and d1 in spy.index:
                r["spy_pct"] = (spy.at[d1, "close"] / spy.at[d0, "open"] - 1) * 100
        trades.append(r)
        return True

    def dep3(name, g, signals, ext, block, sell, tries, bar_stop):
        """The owner's rules on one gap: signals = its DEP2 signal bars, in order."""
        k, free, prev = 0, 0, {}
        for i in signals:
            j = i + 1
            if k == tries:
                break
            e, s = o[j], l[i] if bar_stop else lo5[i - 1]
            if i < free or c[i] > c[g] * (1 + ext) or not (np.isfinite(e) and 0 < s < e):
                continue
            nr = np.searchsorted(rep_bar, i)                # next report, one on the signal day included
            E = int(rep_bar[nr]) if nr < len(rep_bar) else None
            if block and E is not None and E - j < block:
                if in_range[i]:
                    blocked.append((name, ticker, dates.iat[i].date()))
                continue
            x = run_exits(p, j, e, s)
            pct, R, held = x["B_pct"], x["B_R"], x["B_days"]
            why = "" if not np.isfinite(held) else (
                "stop" if l[j + int(held) - 1] < s else "EMA10" if armed_before(j, held, e, s) else "60 days")
            if sell and E is not None and E > j and E - 1 < n and not held <= E - j:
                pct, held, why = (c[E - 1] / e - 1) * 100, E - j, "earnings"
                R = (c[E - 1] - e) / (e - s) if (e - s) / e * 100 >= MIN_RISK_PCT else np.nan
            k += 1
            if in_range[i]:
                known = nr < len(reports) and (reports[nr] - days[j]).astype(int) <= KNOWN_DAYS
                trades.append({
                    "design": name, "ticker": ticker, "gap_date": dates.iat[g].date(),
                    "before_gap": dates.iat[g - 1].date(), "date": dates.iat[i].date(), "bars": j - g,
                    "gap_pct": (o[g] / c[g - 1] - 1) * 100, "entry": e, "stop": s, "risk_pct": (e - s) / e * 100,
                    "rs": rs[i], "on_list": bool(wl[i]), "B_pct": pct, "B_R": R, "B_days": held,
                    "try": k, "why": why, "report": reports[nr].item() if known else None,
                    "day_pct": (c[i] / c[i - 1] - 1) * 100, "vol_x": v[i] / v5[i - 1], **prev})
            if why != "stop":
                break
            free = j + int(held) - 1                        # a new signal counts from the stop-out day's close
            prev = {"first_out": dates.iat[free].date(), "first_pct": pct}

    def armed_before(j, held, e, s):
        """True if exit B's trail (not the 60-day limit) closed the trade on its last day."""
        z = j + int(held) - 1
        return bool((h[j:z] >= 2 * e - s).any() and c[z] < p["e10"][z])

    for gi, g in enumerate(g_idx):
        nxt = g_idx[gi + 1] if gi + 1 < len(g_idx) else n
        if g + 1 < n:
            add("EP", g, g, o[g + 1], l[g])
        floor = c[g - 1] + HOLD_FRAC * (o[g] - c[g - 1])
        seen = dict(held=False, tight=False, base=False)
        done, prev_base, signals = set(), False, []
        for i in range(g + 1, min(g + LAST_BAR + 1, nxt)):
            if c[i] < floor:
                break
            if i < g + FIRST_BAR:
                continue
            loose = c[i] >= p["e20"][i] and rng5[i] >= MIN_RANGE_PCT
            tight = loose and hi5[i] - lo5[i] <= TIGHT_ATR * atr50[i]
            base = tight and v5[i] <= DRY_FRAC * v[g]
            seen["held"] |= bool(loose)
            seen["tight"] |= bool(tight)
            seen["base"] |= bool(base)
            if i + 1 < n:
                if h[i + 1] > hi5[i]:
                    e = max(o[i + 1], hi5[i])
                    for name, ok in (("LOOSE", loose), ("DEP", base)):
                        if ok and name not in done:
                            done.add(name)
                            add(name, g, i, e, lo5[i])
                if ("DEP-V" not in done and prev_base and c[i] > hi5[i - 1]
                        and v[i] >= BREAK_VOL * v5[i - 1]):
                    done.add("DEP-V")
                    add("DEP-V", g, i, o[i + 1], lo5[i - 1])
            if i + 1 < n and prev_base and c[i] > hc5[i - 1] and v[i] > v5[i - 1]:
                signals.append(i)
                if "DEP2" not in done and o[i + 1] > lo5[i - 1]:       # opened above the stop: this is the gap's one signal,
                    done.add("DEP2")            # even if it falls before first_day (then not counted)
                    add("DEP2", g, i, o[i + 1], lo5[i - 1])
            prev_base = base
        for name, rules in VARIANTS.items():
            dep3(name, g, signals, **rules)
        if in_range[g]:
            gaps.append({"ticker": ticker, "date": dates.iat[g].date(), **seen, "trig": "DEP" in done,
                         "young": g + LAST_BAR >= n})
    return trades, gaps, blocked


def compute(df, first_day, last_day, reports=None):
    """(trades, gaps). reports: ticker → its report dates, for the earnings rules."""
    reports = reports or {}
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in ["close", "high", "low", "open", "rs_rating", "rs_rating_3m", "volume", "rs_change_20d_pct"]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    spy = (df[df["ticker"] == C.RS_LINE_BENCHMARK].drop_duplicates("date").set_index("date")
           .sort_index()[["open", "close"]])
    if spy.empty:
        raise RuntimeError(f"Benchmark {C.RS_LINE_BENCHMARK} not found")
    trades, gaps, blocked = [], [], []
    for ticker, data in df.groupby("ticker", sort=True):
        if ticker == C.RS_LINE_BENCHMARK or len(data) < 60 or (data["sector"] == "Index").any():
            continue
        data = data.sort_values("date")
        if not gap_days(data).any():
            continue
        t, g, b = ticker_rows(H.series(data, spy["close"]), ticker, first_day, last_day, spy,
                              reports.get(ticker))
        trades += t
        gaps += g
        blocked += b
    tr = pd.DataFrame(trades)
    tr.attrs["blocked"] = len({b[1:] for b in blocked if b[0] == "DEP3"})
    return tr, pd.DataFrame(gaps)


def stats(g, plan, months=None):
    pct, R = g[f"{plan}_pct"].dropna(), g[f"{plan}_R"].dropna()
    top3 = R.sort_values(ascending=False).iloc[3:]
    out = {"per month": _f(len(g) / months, 1)} if months else {}
    out.update({
        "finished": len(pct), "avg %": _f(pct.mean(), 2, "%"), "median %": _f(pct.median(), 2, "%"),
        "win": _f((pct > 0).mean() * 100 if len(pct) else np.nan, 0, "%"),
        "avg R": _f(R.mean()), "median R": _f(R.median()), "avg R w/o best 3": _f(top3.mean()),
        "risk %": _f(g["risk_pct"].median(), 1, "%"), "avg days": _f(g[f"{plan}_days"].mean(), 1)})
    if plan == "A":
        out["SPY avg %, same days"] = _f(g["spy_pct"].mean(), 2, "%")
    return out


def split_table(tr, col, plan="B", designs=tuple(DESIGNS)):
    return pd.DataFrame([{"design": d, col: k, **stats(g, plan)}
                         for d in designs for k, g in tr[tr["design"] == d].groupby(col, observed=True)])


def verdict(tr):
    R = {d: tr[tr["design"] == d]["B_R"].dropna().sort_values(ascending=False) for d in DESIGNS}
    dep = R["DEP"]
    checks = [
        (f"≥ {MIN_TRADES} finished trades", len(dep) >= MIN_TRADES, str(len(dep))),
        ("average R above 0", dep.mean() > 0, _f(dep.mean())),
        ("still above 0 without its best 3", dep.iloc[3:].mean() > 0, _f(dep.iloc[3:].mean())),
        ("beats LOOSE", dep.mean() > R["LOOSE"].mean(), f"{_f(dep.mean())} vs {_f(R['LOOSE'].mean())}"),
        ("beats EP", dep.mean() > R["EP"].mean(), f"{_f(dep.mean())} vs {_f(R['EP'].mean())}"),
    ]
    out = pd.DataFrame([{"check": a, "result": "pass" if ok else "FAIL", "value": val} for a, ok, val in checks])
    return out, all(ok for _, ok, _ in checks)


def main(argv):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    years = float(argv[0]) if argv and str(argv[0]).strip() else 1.0
    if not 0.5 <= years <= 10:
        raise SystemExit(f"years must be between 0.5 and 10, got {years}")
    now = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    last_day = pd.Timestamp(argv[1]).normalize() if len(argv) > 1 and str(argv[1]).strip() else now
    first_day = last_day - pd.DateOffset(months=int(round(years * 12)))
    q_start = first_day - pd.Timedelta(days=H.WARMUP_DAYS)
    q_end = min(now, last_day + pd.Timedelta(days=100))          # room for 60-day exits
    df = client.query(W.query_sql(f"{q_start:%Y-%m-%d}", f"{q_end:%Y-%m-%d}")).to_dataframe()
    try:
        e = client.query(f"""SELECT DISTINCT ticker, DATE(earnings_date) AS ed FROM `{H.EARNINGS_TABLE}`
                             WHERE earnings_date >= TIMESTAMP('{q_start:%Y-%m-%d}')""").to_dataframe().dropna()
        reports = {t: np.unique(pd.to_datetime(x).to_numpy("datetime64[D]")) for t, x in e.groupby("ticker")["ed"]}
    except Exception as ex:
        rep.warning(f"Report dates could not be read, so DEP3 ran WITHOUT its earnings rules: {ex}")
        reports = {}
    tr, gaps = compute(df, first_day, last_day, reports)
    if tr.empty or gaps.empty:
        rep.section("DEP study", ["No gap days or trades found."])
        rep.write()
        return 0

    # earnings gap = a report on the gap day or after the previous day's close
    try:
        e = H.add_earnings(client, tr.drop(columns="date").rename(columns={"before_gap": "date"})
                           [["ticker", "date"]].drop_duplicates())
        nxt = {(t, d): x for t, d, x in zip(e["ticker"], e["date"], e["earnings"])}
        tr["catalyst"] = ["earnings" if pd.notna(nxt.get((t, b))) and nxt[(t, b)] <= g else "other / unknown"
                          for t, b, g in zip(tr["ticker"], tr["before_gap"], tr["gap_date"])]
    except Exception as ex:
        rep.warning(f"Earnings lookup failed: {ex}")
        tr["catalyst"] = "lookup failed"

    months = years * 12
    tr["RS on signal day"] = np.select([tr["rs"].isna(), tr["rs"] >= C.RS_THRESHOLD, tr["rs"] >= 80],
                                       ["none", f"≥ {C.RS_THRESHOLD}", f"80–{C.RS_THRESHOLD - 1}"], "< 80")
    tr["on watchlist"] = np.where(tr["on_list"], "yes", "no")
    tr["days after gap"] = pd.cut(tr["bars"], [0, 5, 10, 20, 99], labels=["1–5", "6–10", "11–20", "21+"])
    tr["month"] = pd.to_datetime(tr["date"]).dt.strftime("%Y-%m")

    v, passed = verdict(tr)
    rep.section("DEP study", [
        f"Signals {first_day.date()} → {last_day.date()}; {len(gaps):,} gap days in {gaps['ticker'].nunique():,} "
        f"stocks; {len(df):,} price rows incl. warm-up.",
        "Rules and pass bar are fixed in pipeline/dep_study.py. Before costs and slippage. Trades whose exit "
        "isn't known yet are left out of the results.",
        f"Verdict: {'PASSED' if passed else 'DID NOT PASS'} the pass bar. One year is one market: treat either "
        "result as a first look.",
    ])
    rep.table("Pass bar (DEP, exit B)", v)
    old = gaps[~gaps["young"]]
    rep.table("From gap to trade (gaps with their full 30 days behind them)", pd.DataFrame(
        [{"stage": a, "gaps": int(x), "share": _f(x / max(len(old), 1) * 100, 0, "%")} for a, x in [
            ("gap days", len(old)), ("held at least half the gap, above EMA20", old["held"].sum()),
            ("… and got tight", old["tight"].sum()), ("… and volume dried up (full DEP base)", old["base"].sum()),
            ("DEP triggered", old["trig"].sum())]]))
    for plan in PLANS:
        rep.table(f"Results, exit {plan}", pd.DataFrame(
            [{"design": d, **stats(tr[tr["design"] == d], plan, months)} for d in DESIGNS]))
    for col in ("on watchlist", "RS on signal day", "catalyst", "days after gap"):
        rep.table(f"Exit B by {col}", split_table(tr, col), max_rows=40)
    for name in ("DEP", "DEP-V", "DEP2"):
        rep.table(f"{name} by signal month, exit B", split_table(tr, "month", designs=(name,)), max_rows=130)
        rep.table(f"Every {name} trade", trade_list(tr[tr["design"] == name]), max_rows=400)
    d3 = tr[tr["design"].isin(VARIANTS)]
    rep.table(f"DEP3 and what each of its rules changes, exit B ({tr.attrs.get('blocked', 0)} signals turned down "
              "for a report within 10 trading days)",
              pd.DataFrame([{"design": d, **stats(d3[d3["design"] == d], "B", months),
                             "stopped": _f((d3[d3["design"] == d]["why"] == "stop").sum()
                                           / max(d3[d3["design"] == d]["B_days"].notna().sum(), 1) * 100, 0, "%"),
                             "worst %": _f(d3[d3["design"] == d]["B_pct"].min(), 1, "%")} for d in VARIANTS]))
    d3 = d3[d3["design"] == "DEP3"].copy()
    d3["signal day gain"] = pd.cut(d3["day_pct"], [-99, 2, 4, 7, 999], labels=["< 2%", "2–4%", "4–7%", "≥ 7%"], right=False)
    d3["signal volume"] = pd.cut(d3["vol_x"], [0, 1.2, 1.5, 2, 999], labels=["1–1.2x", "1.2–1.5x", "1.5–2x", "≥ 2x"], right=False)
    d3["report date"] = np.where(d3["report"].isna(), "not known", "known")
    d3["sold by"] = d3["why"].replace("", "still open")
    for col in ("try", "sold by", "signal day gain", "signal volume", "catalyst", "on watchlist", "report date", "month"):
        rep.table(f"DEP3 by {col}", split_table(d3, col, designs=("DEP3",)), max_rows=130)
    rep.table("Every DEP3 trade", trade_list(d3), max_rows=400)
    rep.write()
    if len(argv) > 2 and argv[2] == "charts":
        print_charts(chart_export(df, d3))
    return 0


CHART_BEFORE, CHART_AFTER = 60, 60      # trading days before the gap day / after the signal day
CHART_COLS = dict(o="open", h="high", l="low", c="close", e10="EMA10", e20="EMA20", s50="SMA50",
                  s200="SMA200", rsi="RSI")


def chart_export(df, t):
    """One chart per trade: bars around it, and the gap / signal / entry / exit positions in those bars."""
    df = df[df["ticker"].isin(set(t["ticker"]) | {C.RS_LINE_BENCHMARK})].copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in ["close", "high", "low", "open", "rs_rating", "rs_rating_3m", "volume", "rs_change_20d_pct"]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    bench = (df[df["ticker"] == C.RS_LINE_BENCHMARK].drop_duplicates("date").set_index("date")["close"].sort_index())
    num = lambda v, n=6: float(f"{v:.{n}g}") if pd.notna(v) and np.isfinite(v) else None   # noqa: E731
    iso = lambda d: f"{d:%Y-%m-%d}" if pd.notna(d) else None                              # noqa: E731
    out = []
    for ticker, trades in t.groupby("ticker"):
        cd = H.series(df[df["ticker"] == ticker].sort_values("date"), bench)
        pos = {d.date(): k for k, d in enumerate(cd["date"])}
        for _, x in trades.iterrows():
            g, i = pos[x["gap_date"]], pos[x["date"]]
            a, z = max(0, g - CHART_BEFORE), min(len(cd), i + CHART_AFTER + 1)
            w = cd.iloc[a:z]
            closed = pd.notna(x["B_days"])
            info = {k: (w[k].dropna().iloc[-1] if k in w and w[k].notna().any() else None)
                    for k in ("company_name", "sector", "industry")}
            out.append({
                "try": int(x["try"]), "why": x["why"], "rep": iso(x["report"]),
                "fd": iso(x.get("first_out")), "fp": num(x.get("first_pct"), 4),     # the first try's stop-out
                "t": ticker, "name": info["company_name"], "sector": info["sector"], "industry": info["industry"],
                "gap": num(x["gap_pct"], 4), "rs": num(x["rs"], 3), "list": bool(x["on_list"]),
                "cat": x["catalyst"], "entry": num(x["entry"]), "stop": num(x["stop"]),
                "gi": g - a, "si": i - a, "ei": i + 1 - a,
                "xi": i + int(x["B_days"]) - a if closed else None,        # exit bar, EMA10 trail
                "xp": num(x["entry"] * (1 + x["B_pct"] / 100)) if closed else None,
                "pct": num(x["B_pct"], 4), "r": num(x["B_R"], 4),
                "d": [f"{d:%Y-%m-%d}" for d in w["date"]],
                "v": [int(v) if pd.notna(v) else None for v in w["volume"]],
                **{k: [num(v) for v in w[c]] for k, c in CHART_COLS.items()}})
    return sorted(out, key=lambda x: (x["d"][x["si"]], x["t"]))


def print_charts(charts, width=4000):
    import base64
    import gzip
    import json
    b = base64.b64encode(gzip.compress(json.dumps(charts, separators=(",", ":"), allow_nan=False).encode())).decode()
    for k in range(0, len(b), width):
        print("DEPX " + b[k:k + width])


def trade_list(t):
    t = t.sort_values(["date", "ticker"])
    more = {"try": t["try"].astype(int), "sold by": t["why"], "next report": t["report"].fillna("?")} if "try" in t \
        and t["try"].notna().all() else {}
    return pd.DataFrame({
        "ticker": t["ticker"], "gap day": t["gap_date"], "gap": t["gap_pct"].map(lambda x: _f(x, 0, "%")),
        "signal": t["date"], "bars": t["bars"], "entry": t["entry"].map(_f), "stop": t["stop"].map(_f),
        "RS": t["rs"].map(lambda x: _f(x, 0)), "list": t["on watchlist"], "catalyst": t["catalyst"],
        "A R": t["A_R"].map(_f), "B R": t["B_R"].map(_f),
        "B %": t["B_pct"].map(lambda x: _f(x, 1, "%")), **more})


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
