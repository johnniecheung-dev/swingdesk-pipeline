"""Read-only: monthly RS rotation (top 30 stocks), 2015 → today, against an equal-weight portfolio.

  python -m pipeline.rotation_test            Nothing is written anywhere.
  python -m pipeline.rotation_test drawdown   only ORIGINAL's max drawdown, stock by stock
  python -m pipeline.rotation_test top50      only ORIGINAL with 50 slots against 30 (see TOP 50 below)
  python -m pipeline.rotation_test stuck      only KEEP with and without stuck stocks (see STUCK below)

All rules and the pass bar were fixed BEFORE the first run (agreed with the owner 2026-12-25).

  rank         close of the last trading day of a month
  buy / sell   open of the next month's first day / close of its last day (everything is sold)
  eligible     RS ≥ 90, average dollar volume of the 20 days up to the rank day ≥ $8M
  choosing     highest RS; ties by RS 3M, then 20-day dollar volume, then ticker
  ORIGINAL     30 slots of 1/30 each; an empty slot stays in cash
  SMOOTH       same ranking, at most 6 stocks per sector, weights ∝ 1 / 60-day volatility,
               no weight above 2/30 (what the cap cuts off stays in cash)
  EQUAL-WEIGHT every liquid stock with an RS rating, same buy and sell days, same costs:
               the gap to it is what choosing by RS adds
  costs        0.2% per side
  excluded     index tickers; GME and RGC (as in the owner's script; removing two big winners is
               the cautious choice, and a run with them is shown); one of any two tickers with the
               same close and volume on the rank day; IAC and GLPG (old names of PPLI and LKFT)
  stops trading during the month → sold at its last close

Pass bar, per version: at least 3 points a year above EQUAL-WEIGHT over the whole period AND in both
2015–2020 and 2021–today; daily max drawdown no worse than −35%.
Other rows and tables are information only and cannot turn a fail into a pass.
Prices are not dividend-adjusted; SPY and QQQ are price only.

TOP 50 (fixed 2026-12-26, before its first run): the same rules with 50 slots of 1/50. It replaces 30 only
if its max drawdown is at least 5 points smaller AND its CAGR is no more than 2 points lower. This compares
two sizes; it cannot turn the failed pass bar above into a pass.
KEEP rows (information only): the same picks, but a stock that stays on the list is kept, not sold and bought
back. All trades are at the first open of the month: sell what dropped off, buy what is new, bring every
holding back to an equal slot. Costs are charged only on what is traded.

STUCK (fixed 2027-01-01, before its first run): a stock under a takeover offer keeps a high RS but hardly moves. Stuck
= the median of its last 10 daily moves, up or down, is under 0.25% on the rank day. Momentum 50 leaves these out if
that costs KEEP no more than 1 point a year and its max drawdown gets no more than 2 points deeper, for 50 and for 30.
The limit was 0.5% in the first run (passed, run 53135440603). It was lowered because of what it caught, not because of
returns: 101 of the 115 stocks skipped had moves of 0.25% or more, mostly calm stocks with no offer (GMAB on 2026-12-31).
"""
import sys

import numpy as np
import pandas as pd

from . import config as C
from .report import Report

TOP_N, RS_MIN, LIQ_MIN, COST = 30, 90, 8e6, 0.002
SECTOR_MAX, WEIGHT_CAP = 6, 2 / TOP_N
EDGE_MIN, DD_FLOOR = 0.03, -0.35
FIRST_YEAR, SPLIT_YEAR = 2015, 2021
DD_GAIN_MIN, CAGR_LOSS_MAX = 0.05, 0.02     # top 50 against top 30
STUCK_DAYS, STUCK_MOVE = 10, 0.0025
STUCK_CAGR_LOSS, STUCK_DD_LOSS = 0.01, 0.02
HINDSIGHT = ["GME", "RGC"]
OLD_NAMES = ["IAC", "GLPG"]
GONE = ["TWTR", "ATVI", "SIVB", "FRC", "SGEN", "SPLK", "ZEN", "HZNP"]
FIELDS = ["open", "close", "volume", "rs_rating", "rs_rating_3m"]


def sql(since, until=None):
    return f"""
SELECT ticker, date, ANY_VALUE(open) AS open, ANY_VALUE(close) AS close, ANY_VALUE(volume) AS volume,
       ANY_VALUE(rs_rating) AS rs_rating, ANY_VALUE(rs_rating_3m) AS rs_rating_3m
FROM `{C.PRICE_TABLE}`
WHERE date >= DATE '{since}'{f" AND date <= DATE '{until}'" if until else ""} AND close > 0
GROUP BY ticker, date
"""


SQL = sql(f"{FIRST_YEAR - 1}-08-01")
PROFILE_SQL = f"SELECT ticker, ANY_VALUE(sector) AS sector FROM `{C.PROFILE_TABLE}` GROUP BY ticker"


# ── data ─────────────────────────────────────────────────────────────────
def build(df):
    """Date × ticker tables on SPY's calendar, plus the rolling figures known at each close."""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for c in FIELDS:
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    cal = pd.DatetimeIndex(sorted(df.loc[df["ticker"] == C.REFERENCE_TICKER, "date"].unique()))
    m = {c: df.pivot(index="date", columns="ticker", values=c).reindex(cal) for c in FIELDS}
    m["open"] = m["open"].where(m["open"] > 0)
    dv = m["close"] * m["volume"]
    m["dv1"] = dv
    m["dv20"] = dv.rolling(20, min_periods=15).mean()
    m["vol60"] = m["close"].pct_change(fill_method=None).rolling(60, min_periods=40).std()
    m["move"] = m["close"].pct_change(fill_method=None).abs().rolling(STUCK_DAYS, min_periods=8).median()
    return m


def periods(cal):
    """(rank day, first day, last day) as positions in the calendar, one per month held."""
    ym = np.asarray(cal.year * 12 + cal.month)
    first = np.flatnonzero(np.r_[False, ym[1:] != ym[:-1]])
    last = np.r_[first[1:] - 1, len(cal) - 1]
    return [(a - 1, a, b) for a, b in zip(first, last) if cal[a].year >= FIRST_YEAR]


def candidates(m, r, a, sector, exclude, lookahead=False):
    """Liquid stocks with an RS rating at rank day r, best first."""
    d = pd.DataFrame({"rs": m["rs_rating"].iloc[r], "rs3": m["rs_rating_3m"].iloc[r],
                      "dv": m["dv1"].iloc[a] if lookahead else m["dv20"].iloc[r],
                      "vol": m["vol60"].iloc[r], "close": m["close"].iloc[r], "volume": m["volume"].iloc[r],
                      "move": m["move"].iloc[r]})
    d = d[~d.index.isin(exclude) & d["rs"].notna() & (d["dv"] >= LIQ_MIN)]
    d["sector"] = [sector.get(t) or "Unknown" for t in d.index]
    d["ticker"] = d.index
    d.index.name = None
    d = d.sort_values(["rs", "rs3", "dv", "ticker"], ascending=[False, False, False, True])
    return d if lookahead else d.drop_duplicates(["close", "volume"])


def weights(d, kind, top_n=TOP_N):
    if kind == "EW":
        return pd.Series(1 / len(d), index=d.index) if len(d) else pd.Series(dtype=float)
    d = d[d["rs"] >= RS_MIN]
    if kind == "ORIGINAL":
        return pd.Series(1 / top_n, index=d.index[:top_n])
    d = d[d["vol"] > 0]
    d = d[d.groupby("sector").cumcount() < SECTOR_MAX].head(TOP_N)
    w = 1 / d["vol"]
    return (w / w.sum() * len(d) / TOP_N).clip(upper=WEIGHT_CAP)


# ── simulation ───────────────────────────────────────────────────────────
def simulate(m, sector, kind, exclude, cost=COST, lookahead=False, top_n=TOP_N):
    """Daily equity (starts at 1 on the first rank day), one row per trade, and names held per month."""
    cal = m["close"].index
    ps = periods(cal)
    eq, trades, held = {cal[ps[0][0]]: 1.0}, [], []
    v = 1.0
    for r, a, b in ps:
        w = weights(candidates(m, r, a, sector, exclude, lookahead), kind, top_n)
        o = m["open"].iloc[a].reindex(w.index)
        w, o = w[o.notna()], o[o.notna()]              # no bar on the buy day: the slot stays in cash
        held.append(len(w))
        px = m["close"].iloc[a:b + 1][w.index].copy()
        px.iloc[0] = px.iloc[0].fillna(o)
        rel = px.ffill() / o
        day = v * (1 - w.sum()) + v * (1 - cost) * (rel * w).sum(axis=1)
        gross = rel.iloc[-1]
        day.iloc[-1] = v * (1 - w.sum()) + v * (1 - cost) ** 2 * (gross * w).sum()
        eq.update(day.to_dict())
        net = gross * (1 - cost) ** 2 - 1
        trades.append(pd.DataFrame({"month": f"{cal[a]:%Y-%m}", "ticker": w.index, "ret": net.values,
                                    "contrib": (net * w).values}))
        v = float(day.iloc[-1])
    return pd.Series(eq).sort_index(), pd.concat(trades, ignore_index=True), held


def keep_equity(m, plan, cost=COST, top_n=TOP_N):
    """Daily equity (starts at 1) of a list that changes now and then, and what was held after each change.
    plan: (rank day, first day, last day, names) per list, days as positions in the calendar. Also used by momentum.py."""
    cal, close = m["close"].index, m["close"].ffill()
    eq, held = {cal[plan[0][0]]: 1.0}, []
    cash, shares = 1.0, pd.Series(dtype=float)
    for r, a, b, names in plan:
        names = names[m["open"].iloc[a].reindex(names).notna()]      # no bar on the buy day: slot stays in cash
        both = shares.index.union(names)
        price = m["open"].iloc[a].reindex(both).fillna(close.iloc[r].reindex(both))   # stopped: last close
        cur = (shares.reindex(both) * price).fillna(0.0)
        total = cash + cur.sum()
        target = pd.Series(0.0, index=both)
        target[names] = total / top_n
        fee = cost * (target - cur).abs().sum()
        target[names] = (total - fee) / top_n
        cash = total - fee - target.sum()
        new = len(names.difference(shares.index))
        shares = (target / price)[names]
        day = cash + (close.iloc[a:b + 1][names] * shares).sum(axis=1)
        eq.update(day.to_dict())
        held.append({"new": new, "share": close.iloc[b][names] * shares / day.iloc[-1]})   # of the account, at the last close
    return pd.Series(eq).sort_index(), held


def not_stuck(d):
    return d[~(d["move"] < STUCK_MOVE)]


def simulate_keep(m, sector, exclude, cost=COST, top_n=TOP_N, keep=lambda d: d):
    """Daily equity of the KEEP version, and the number of new names per month."""
    plan = [(r, a, b, weights(keep(candidates(m, r, a, sector, exclude)), "ORIGINAL", top_n).index)
            for r, a, b in periods(m["close"].index)]
    eq, held = keep_equity(m, plan, cost, top_n)
    return eq, [h["new"] for h in held]


def not_stocks(tickers, sector):
    """Left out of the ranking: index tickers, old names, GME and RGC."""
    return ({t for t in tickers if sector.get(t) == "Index"} | set(C.BREADTH_EXCLUDE) | set(OLD_NAMES) | set(HINDSIGHT))


def random_ties(m, sector, exclude, runs=200, seed=1):
    """CAGRs of ORIGINAL when equal RS scores are ordered at random."""
    rng = np.random.default_rng(seed)
    cal, growth = m["close"].index, np.ones(runs)
    ps = periods(cal)
    for r, a, b in ps:
        d = candidates(m, r, a, sector, exclude)
        d = d[d["rs"] >= RS_MIN]
        o = m["open"].iloc[a].reindex(d.index)
        last = m["close"].iloc[a:b + 1][d.index].ffill().iloc[-1].fillna(o)
        net = (last / o * (1 - COST) ** 2 - 1).fillna(0).to_numpy()
        rs = d["rs"].to_numpy()
        for i in range(runs):
            pick = np.lexsort((rng.random(len(rs)), -rs))[:TOP_N]
            growth[i] *= 1 + net[pick].sum() / TOP_N
    years = (cal[-1] - cal[ps[0][0]]).days / 365.25
    return growth ** (1 / years) - 1


def stock_pnl(m, sector, kind, exclude, eq, top, low, cost=COST):
    """Each stock's profit or loss between the closes of `top` and `low`, in units of the account's
    start value, and the days it was held. The profits add up to eq[low] - eq[top]."""
    cal, out = m["close"].index, []
    for r, a, b in periods(cal):
        if cal[b] <= top or cal[a] > low:
            continue
        w = weights(candidates(m, r, a, sector, exclude), kind)
        o = m["open"].iloc[a].reindex(w.index)
        w, o = w[o.notna()], o[o.notna()]
        px = m["close"].iloc[a:b + 1][w.index].copy()
        px.iloc[0] = px.iloc[0].fillna(o)
        val = eq.iloc[eq.index.get_loc(cal[r])] * w * (1 - cost) * (px.ffill() / o)
        val.iloc[-1] *= 1 - cost
        cost_in = eq[cal[r]] * w
        start = val.loc[top] if cal[a] <= top else cost_in
        end = val.loc[min(low, cal[b])]
        out.append(pd.DataFrame({"ticker": w.index, "pnl": (end - start).values, "month": f"{cal[a]:%Y-%m}",
                                 "price_ret": (px.ffill().loc[min(low, cal[b])] /
                                               (px.ffill().loc[top] if cal[a] <= top else o) - 1).values}))
    return pd.concat(out, ignore_index=True)


def drawdown_report(m, sector, base):
    eq, _, _ = simulate(m, sector, "ORIGINAL", base)
    dd, top, low = drawdown(eq)
    p = stock_pnl(m, sector, "ORIGINAL", base, eq, top, low)
    total = eq[low] - eq[top]
    if abs(p["pnl"].sum() - total) > 1e-9:
        raise RuntimeError(f"stock P&L {p['pnl'].sum()} does not add up to the account's {total}")
    g = p.groupby("ticker").agg(pnl=("pnl", "sum"), months=("month", "count"), held=("month", " ".join),
                                worst_month=("price_ret", "min")).sort_values("pnl")
    rep = Report()
    rep.section("ORIGINAL's max drawdown, stock by stock", [
        f"{top:%Y-%m-%d} → {low:%Y-%m-%d}: {pct(dd)}; $100k account ${eq[top] * 100:,.1f}k → ${eq[low] * 100:,.1f}k.",
        f"{len(g)} stocks held, {(g['pnl'] < 0).sum()} lost money; losses ${g.pnl[g.pnl < 0].sum() * 100:,.1f}k, "
        f"gains ${g.pnl[g.pnl > 0].sum() * 100:,.1f}k; worst 10 together ${g.pnl.head(10).sum() * 100:,.1f}k."])
    t = g.head(20).reset_index()
    t["sector"] = [sector.get(x, "") for x in t["ticker"]]
    t["pnl"], t["worst_month"] = [f"${x * 1e5:,.0f}" for x in t["pnl"]], t["worst_month"].map(pct)
    rep.table("Biggest losers", t)
    bm = p.groupby("month")["pnl"].sum()
    rep.table("By month", pd.DataFrame({"month": bm.index, "pnl": [f"${x * 1e5:,.0f}" for x in bm]}))
    names = list(g.index[:10])
    print("DD_CSV_BEGIN\ndate," + ",".join(names))
    for d, r in m["close"].loc[top - pd.Timedelta(days=90):low + pd.Timedelta(days=90), names].iterrows():
        print(f"{d:%Y-%m-%d}," + ",".join("" if pd.isna(x) else f"{x:.4f}" for x in r))
    print("DD_CSV_END")
    rep.write()
    return 0


# ── measures ─────────────────────────────────────────────────────────────
def cagr(eq):
    return (eq.iloc[-1] / eq.iloc[0]) ** (365.25 / (eq.index[-1] - eq.index[0]).days) - 1


def halves(eq):
    cut = eq.index[eq.index.year < SPLIT_YEAR][-1]
    return cagr(eq[:cut]), cagr(eq[cut:])


def drawdown(eq):
    dd = eq / eq.cummax() - 1
    low = dd.idxmin()
    return dd.min(), eq[:low].idxmax(), low


def monthly(eq):
    return eq.groupby(eq.index.to_period("M")).last().pct_change().dropna()


def yearly(eq):
    y = eq.groupby(eq.index.year).last().pct_change().dropna()
    return y


def verdict(eq, ew):
    gaps = [cagr(eq) - cagr(ew)] + [x - y for x, y in zip(halves(eq), halves(ew))]
    dd = drawdown(eq)[0]
    return all(g >= EDGE_MIN for g in gaps) and dd >= DD_FLOOR, gaps, dd


def pct(v, d=1):
    return "" if v is None or not np.isfinite(v) else f"{v * 100:.{d}f}%"


def row(name, eq):
    h1, h2 = halves(eq)
    dd, top, low = drawdown(eq)
    mr, y = monthly(eq), yearly(eq)
    under = eq < eq.cummax()
    longest = under.groupby((~under).cumsum()).sum().max()
    return {"portfolio": name, "CAGR": pct(cagr(eq)), "2015–2020": pct(h1), "2021–today": pct(h2),
            "max drawdown": pct(dd), "from → to": f"{top:%Y-%m} → {low:%Y-%m}",
            "volatility": pct(mr.std() * 12 ** 0.5), "worst month": pct(mr.min()),
            "longest below high (days)": int(longest), "positive years": f"{(y > 0).sum()}/{len(y)}"}


def better_size(eq30, eq50):
    """The TOP 50 rule: (50 replaces 30?, drawdown points saved, CAGR points gained)."""
    saved, gained = drawdown(eq50)[0] - drawdown(eq30)[0], cagr(eq50) - cagr(eq30)
    return saved >= DD_GAIN_MIN and gained >= -CAGR_LOSS_MAX, saved, gained


def top50_report(m, sector, base):
    cal = m["close"].index
    start = periods(cal)[0][0]
    res = {n: simulate(m, sector, "ORIGINAL", base, top_n=n) for n in (30, 50)}
    ok, saved, gained = better_size(res[30][0], res[50][0])
    bench = {}
    for t in ("SPY", "QQQ"):
        if t in m["close"].columns:
            x = m["close"][t].iloc[start:].ffill()
            bench[t] = x / x.iloc[0]
    rep = Report()
    rep.section("Monthly RS rotation: top 50 against top 30", [
        f"{cal[start + 1]:%Y-%m-%d} → {cal[-1]:%Y-%m-%d}. Rules: top of pipeline/rotation_test.py, fixed before the run.",
        f"Max drawdown {saved * 100:+.1f} points smaller (needs ≥ +{DD_GAIN_MIN * 100:.0f}), CAGR {gained * 100:+.1f} "
        f"points (needs ≥ −{CAGR_LOSS_MAX * 100:.0f}).",
        f"Top 50 replaces top 30: {'YES' if ok else 'NO'}",
        "Delisted stocks are missing from the data, so every rotation figure is flattered."])
    rep.table("Results at 0.2% per side", pd.DataFrame(
        [row(f"{t} buy & hold (price only)", x) for t, x in bench.items()]
        + [row("Equal-weight, all liquid stocks", simulate(m, sector, "EW", base)[0])]
        + [row(f"Top {n}", res[n][0]) for n in (30, 50)]
        + [row(f"Top {n}, cost 0.5% per side", simulate(m, sector, "ORIGINAL", base, cost=0.005, top_n=n)[0])
           for n in (30, 50)]))
    keep = {(n, c): simulate_keep(m, sector, base, c, n) for n in (30, 50) for c in (COST, 0.005)}
    rep.table("Information only: KEEP (hold what stays, resize monthly)", pd.DataFrame(
        [row(f"Top {n}, cost {c:.1%} per side", keep[n, c][0]) for n, c in keep]))
    yt = pd.DataFrame({**{t: yearly(x) for t, x in bench.items()}, **{f"Top {n}": yearly(res[n][0]) for n in (30, 50)},
                       "Top 50 KEEP": yearly(keep[50, COST][0])})
    rep.table("Return by year", yt.apply(lambda c: c.map(pct)).reset_index(names="year"), max_rows=30)
    rep.section("Names held", [f"Top {n}: {np.mean(res[n][2]):.1f} on average, at least {min(res[n][2])}; "
                                f"{np.mean(keep[n, COST][1][1:]):.1f} new names a month" for n in (30, 50)])
    rep.write()
    return 0


def stuck_report(m, sector, base):
    cal, rep, rows, ok = m["close"].index, Report(), [], True
    for n in (50, 30):
        a, b = (simulate_keep(m, sector, base, top_n=n, keep=k)[0] for k in (lambda d: d, not_stuck))
        ok &= cagr(b) >= cagr(a) - STUCK_CAGR_LOSS and drawdown(b)[0] >= drawdown(a)[0] - STUCK_DD_LOSS
        rows += [row(f"Top {n} KEEP", a), row(f"Top {n} KEEP without stuck stocks", b)]
    out, moves = [], []
    for r, a, b in periods(cal):
        d = candidates(m, r, a, sector, base)
        d = d[d["rs"] >= RS_MIN].head(50)
        moves += list(d["move"].dropna() * 100)
        out += [{"picked": f"{cal[r]:%Y-%m-%d}", "ticker": t, "rank": list(d.index).index(t) + 1, "RS": d["rs"][t],
                 "median move": f"{d['move'][t]:.2%}", "month after": pct(m["close"][t].iloc[r:b + 1].ffill().iloc[-1] / m["close"][t].iloc[r] - 1)}
                for t in d.index if d["move"][t] < STUCK_MOVE]
    rep.table(f"Leaving out stuck stocks (median of {STUCK_DAYS} daily moves under {STUCK_MOVE:.2%}): {'PASS' if ok else 'FAIL'}",
              pd.DataFrame(rows), note="Rule and bar: STUCK at the top of pipeline/rotation_test.py, fixed before the run.")
    q = np.quantile(moves, [.01, .02, .05, .1, .5])
    rep.section("Median daily move of every top 50 pick", ["lowest 1%, 2%, 5%, 10% and the middle: " + ", ".join(f"{v:.2f}%" for v in q)])
    rep.table(f"Stuck stocks in the top 50 ({len(out)})", pd.DataFrame(out[::-1]), max_rows=150)
    r = len(cal) - 1
    d = candidates(m, r, None, sector, base).head(60)
    rep.table(f"Calmest of the 60 strongest on {cal[r]:%Y-%m-%d}", pd.DataFrame(
        {"ticker": d.index, "RS": d["rs"].values, "median move": [f"{v:.2%}" for v in d["move"]], "v": d["move"].values})
        .sort_values("v").drop(columns="v").head(10))
    rep.write()
    return 0


# Leader drawdown: plan and pass marks in notes/TEST_leader_drawdown.md, fixed before the run
PEAK_DAYS, PEAK_FALL = 63, 0.10


def below_peak(eq):
    """Fall from the highest close of the last PEAK_DAYS days, that day included (0 = at the peak)."""
    return eq / eq.rolling(PEAK_DAYS, min_periods=1).max() - 1


def leaders_report(m, sector, base):
    eq = simulate_keep(m, sector, base, top_n=50, keep=not_stuck)[0]
    low = below_peak(eq)
    print("LEADERS_CSV_BEGIN\ndate,top50,below")
    for d in eq.index:
        print(f"{d:%Y-%m-%d},{eq[d]:.5f},{low[d]:.5f}")
    print("LEADERS_CSV_END")
    on = low <= -PEAK_FALL
    rep = Report()
    rep.table(f"Days the top 50 was {PEAK_FALL:.0%} or more below its {PEAK_DAYS}-day peak", pd.DataFrame(
        [{"year": y, "days": int(g.sum()), "of": len(g), "separate periods": int((g & ~on.shift(1, fill_value=False)[g.index]).sum())}
         for y, g in on.groupby(on.index.year)]), max_rows=30)
    rep.write()
    return 0


def main(argv):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    df = client.query(SQL).to_dataframe()
    sector = client.query(PROFILE_SQL).to_dataframe().set_index("ticker")["sector"].dropna().to_dict()
    n_rows, last_seen = len(df), pd.to_datetime(df.groupby("ticker")["date"].max())
    m = build(df)
    del df
    cal = m["close"].index
    ps = periods(cal)
    index_like = [t for t in m["close"].columns if sector.get(t) == "Index"] + list(C.BREADTH_EXCLUDE)
    base = not_stocks(m["close"].columns, sector)

    if argv and argv[0].strip() == "drawdown":
        return drawdown_report(m, sector, base)
    if argv and argv[0].strip() == "top50":
        return top50_report(m, sector, base)
    if argv and argv[0].strip() == "stuck":
        return stuck_report(m, sector, base)
    if argv and argv[0].strip() == "leaders":
        return leaders_report(m, sector, base)

    eqs, trades, held = {}, {}, {}
    for k in ["ORIGINAL", "SMOOTH", "EW"]:
        eqs[k], trades[k], held[k] = simulate(m, sector, k, base)
    spy = m["close"][C.REFERENCE_TICKER].iloc[ps[0][0]:]
    spy = spy / spy.iloc[0]

    print("CURVE_CSV_BEGIN\ndate,SPY,EW,ORIGINAL,SMOOTH")
    for d in spy.index:
        print(f"{d:%Y-%m-%d},{spy[d]:.5f}," + ",".join(f"{eqs[k][d]:.5f}" for k in ["EW", "ORIGINAL", "SMOOTH"]))
    print("CURVE_CSV_END")

    rep = Report()
    lines, verdicts = [], []
    for k in ["ORIGINAL", "SMOOTH"]:
        ok, gaps, dd = verdict(eqs[k], eqs["EW"])
        diff = monthly(eqs[k]) - monthly(eqs["EW"])
        verdicts.append({"version": k, "gap to equal-weight, whole": f"{gaps[0] * 100:+.1f} pts",
                         "2015–2020": f"{gaps[1] * 100:+.1f} pts", "2021–today": f"{gaps[2] * 100:+.1f} pts",
                         "max drawdown": pct(dd), "t-stat of monthly gap":
                         f"{diff.mean() / diff.std() * len(diff) ** 0.5:.2f}", "PASS": "yes" if ok else "NO"})
    ended = last_seen[last_seen < cal[-1] - pd.Timedelta(days=30)]
    lines += [f"{cal[ps[0][1]]:%Y-%m-%d} → {cal[-1]:%Y-%m-%d}, {len(ps)} months, {n_rows:,} price rows, "
              f"{m['close'].shape[1]:,} tickers.",
              "Rules and pass bar: top of pipeline/rotation_test.py, fixed before the run.",
              f"Survivorship: {len(ended):,} tickers stop trading more than 30 days before the end. "
              f"Known acquired/failed names present: {', '.join(t for t in GONE if t in last_seen.index) or 'none'} "
              f"(checked {', '.join(GONE)})."]
    rep.section("Monthly RS rotation test", lines)
    rep.table("Verdict (needs +3 points in all three columns and drawdown ≥ −35%)", pd.DataFrame(verdicts))
    rep.table("Results at 0.2% per side", pd.DataFrame(
        [row("SPY buy & hold (price only)", spy)] + [row(k, eqs[k]) for k in ["EW", "ORIGINAL", "SMOOTH"]]))

    info = []
    for c in (0.0, 0.0005, 0.005):
        for k in ["EW", "ORIGINAL", "SMOOTH"]:
            info.append(row(f"{k}, cost {c:.2%} per side", simulate(m, sector, k, base, cost=c)[0]))
    for k in ["ORIGINAL", "SMOOTH"]:
        info.append(row(f"{k} with GME and RGC", simulate(m, sector, k, base - set(HINDSIGHT))[0]))
    info.append(row("Old script's rules (buy-day volume, 0.05% cost, duplicates in)",
                    simulate(m, sector, "ORIGINAL", set(index_like) | set(HINDSIGHT), 0.0005, True)[0]))
    rep.table("Information only", pd.DataFrame(info), max_rows=30)

    rt = random_ties(m, sector, base)
    luck = []
    for k in ["ORIGINAL", "SMOOTH"]:
        mr = monthly(eqs[k]).sort_values(ascending=False)
        yrs = (cal[-1] - cal[ps[0][0]]).days / 365.25
        luck.append({"version": k, "CAGR": pct(cagr(eqs[k])),
                     "best 5 months at 0%": pct((1 + mr.iloc[5:]).prod() ** (1 / yrs) - 1),
                     "best 10 months at 0%": pct((1 + mr.iloc[10:]).prod() ** (1 / yrs) - 1),
                     "win rate of trades": pct((trades[k]["ret"] > 0).mean()),
                     "median trade": pct(trades[k]["ret"].median()), "average names": f"{np.mean(held[k]):.1f}"})
    rep.table("How much depends on a few months", pd.DataFrame(luck))
    rep.section("ORIGINAL with equal RS scores ordered at random, 200 runs", [
        f"CAGR: lowest {pct(rt.min())}, 5% {pct(np.quantile(rt, .05))}, median {pct(np.median(rt))}, "
        f"95% {pct(np.quantile(rt, .95))}, highest {pct(rt.max())}."])

    yt = pd.DataFrame({"SPY": yearly(spy), **{k: yearly(eqs[k]) for k in ["EW", "ORIGINAL", "SMOOTH"]}})
    yt = yt.apply(lambda c: c.map(pct))
    n_liq = pd.Series(held["EW"]).groupby([cal[a].year for _, a, _ in ps]).mean()
    n_end = ended.groupby(ended.dt.year).size()
    yt["liquid stocks"] = [f"{n_liq.get(y, 0):.0f}" for y in yt.index]
    yt["tickers that stopped trading"] = [str(n_end.get(y, 0)) for y in yt.index]
    rep.table("Return by year", yt.reset_index(names="year"), max_rows=30)
    big = pd.concat([trades[k].assign(version=k).nlargest(12, "contrib") for k in ["ORIGINAL", "SMOOTH"]])
    big["ret"], big["contrib"] = big["ret"].map(pct), big["contrib"].map(pct)
    rep.table("Biggest winners (check for bad prices); contrib = effect on the account that month",
              big[["version", "month", "ticker", "ret", "contrib"]], max_rows=30)
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
