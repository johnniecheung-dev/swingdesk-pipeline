"""Read-only portfolio backtest of the watchlist signals, 2016 → today, against SPY buy-and-hold.

  python -m pipeline.portfolio_test [FIRST_DAY]     default 2016-01-01. Nothing is written anywhere.

One simulated account per (entry set × sizing). All numbers fixed BEFORE the run (agreed with the
owner 2026-12-22):

  account      $100,000, compounding, no margin; at most MAX_POS positions, one per stock
  liquidity    only stocks whose 20-day average dollar volume up to the signal day is ≥ $10M
  entries      signal at the close of a watchlist day, order for the next day:
                 LP   current LP signal             ALL  LP, EPR, BF or PP
                 BO   buy-stop at the 5-day high    NEW  stock newly on the watchlist
               market order at the open (BO: filled at the 5-day high, or the open if above it)
  choosing     more signals than free slots → highest RS first
  earnings     no new trade if the next report is within EARN_BLOCK trading days of the entry day
  risk         regime sizing: BULLISH 1%, CHOPPY 0.5%, BEAR/RISK-OFF 0.25% of the account (previous
               close); flat sizing: always 1%. Position ≤ 10% of the account; never more than the cash.
  stop         pad stop = lowest low of the 5 days up to the signal day; no trade if the entry is
               less than 1% above it. Stop hit → out at the stop (or the open, if it gaps below).
  managing     when the high reaches +1R: stop to breakeven, and from the next day a close below
               EMA20 sells at the next open. No time limit.
  earnings     at the close of the last trading day before a report: open profit ≥ 2R → sell half
  exit         (the rest keeps its stop); otherwise sell all.
  costs        0.1% per side.
Prices are not dividend-adjusted, and SPY is price only (no dividends, ~1.5%/year).
"""
import sys
from collections import defaultdict

import numpy as np
import pandas as pd

from . import breadth as BR
from . import config as C
from . import history as H
from . import watchlist as W
from .report import Report

START_CASH = 100_000.0
MAX_POS = 10
POS_CAP = 0.10
COST = 0.001
EARN_BLOCK = 10
CUSHION_R = 2.0
MIN_RISK_PCT = 1.0
LIQ_MIN = 10e6       # 20-day average dollar volume (close × volume) up to the signal day; added 2026-12-22
PAD_N = 5
RISK = {"BULLISH": 0.01, "CHOPPY": 0.005, "BEAR/RISK-OFF": 0.0025}
UNKNOWN_REGIME = "CHOPPY"
KINDS = ["LP", "ALL", "BO", "NEW"]
PASS_POSITIVE_YEARS = 7
F_LP, F_EPR, F_BF, F_PP, F_NEW = 1, 2, 4, 8, 16


# ── data ─────────────────────────────────────────────────────────────────
def build_universe(df, cal, first_day):
    """Per-ticker arrays on the global calendar `cal` and the candidate list for each day."""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in ["close", "high", "low", "open", "rs_rating", "rs_rating_3m", "volume", "rs_change_20d_pct"]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    bench = (df[df["ticker"] == C.RS_LINE_BENCHMARK][["date", "close"]]
             .drop_duplicates("date").set_index("date")["close"].sort_index())
    rs_col = "rs_rating_3m" if C.RS_HORIZON == "3m" else "rs_rating"
    cal_idx = pd.Index(cal)
    first_day = pd.Timestamp(first_day)
    tick, cand = {}, defaultdict(list)
    for ticker, data in df.groupby("ticker", sort=True):
        if (ticker == C.RS_LINE_BENCHMARK or len(data) < 60 or (data["sector"] == "Index").any()
                or not (data.loc[data["date"] >= first_day, rs_col] >= C.RS_THRESHOLD).any()):
            continue
        cd = H.series(data.sort_values("date"), bench).reset_index(drop=True)
        g = cal_idx.get_indexer(cd["date"])
        keep = g >= 0
        if not keep.any():
            continue
        cd, g = cd[keep].reset_index(drop=True), g[keep]
        q = cd["qualified"].to_numpy(bool)
        prev_q = np.concatenate([[False], q[:-1]])
        flags = (F_LP * cd["new_launch_pad"].fillna(False).to_numpy(bool)
                 + F_EPR * cd["new_epr"].fillna(False).to_numpy(bool)
                 + F_BF * cd["new_bull_flag"].fillna(False).to_numpy(bool)
                 + F_PP * cd["new_pocket_pivot"].fillna(False).to_numpy(bool)
                 + F_NEW * (q & ~prev_q))
        rs = pd.to_numeric(cd[rs_col], errors="coerce").to_numpy(float)
        dv20 = ((cd["close"] * pd.to_numeric(cd["volume"], errors="coerce"))
                .rolling(20, min_periods=20).mean().to_numpy(float))
        a = {k: cd[col].to_numpy(float) for k, col in
             [("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("e20", "EMA20")]}
        a["cf"] = cd["close"].ffill().to_numpy(float)          # last known close, for valuing positions
        a["lo5"] = cd["low"].rolling(PAD_N, min_periods=PAD_N).min().to_numpy(float)
        a["hi5"] = cd["high"].rolling(PAD_N, min_periods=PAD_N).max().to_numpy(float)
        loc = np.full(len(cal), -1, dtype=np.int32)
        loc[g] = np.arange(len(g), dtype=np.int32)
        a["loc"], a["last_g"] = loc, int(g[-1])
        tick[ticker] = a
        for i in np.flatnonzero(q):
            if np.isfinite(a["lo5"][i]):
                cand[int(g[i])].append((-(rs[i] if np.isfinite(rs[i]) else 0), ticker, int(flags[i]), i,
                                        bool(dv20[i] >= LIQ_MIN)))
    for k in cand:
        cand[k].sort()
    return tick, cand


def earnings_index(e, cal):
    """ticker → sorted array of calendar indexes of report days (first trading day ≥ the date)."""
    out = {}
    if e is None or e.empty:
        return out
    cal_v = np.asarray(pd.to_datetime(pd.Series(cal)).values)
    e = e.dropna()
    e["ed"] = pd.to_datetime(e["ed"])
    for t, g in e.groupby("ticker"):
        idx = np.searchsorted(cal_v, np.sort(g["ed"].values))
        out[t] = np.unique(idx[idx < len(cal)])
    return out


def next_earn(earn, ticker, g):
    """Calendar index of the next report on or after day g, or None (none known)."""
    arr = earn.get(ticker)
    if arr is None or not len(arr):
        return None
    k = np.searchsorted(arr, g)
    return int(arr[k]) if k < len(arr) else None


# ── simulation ───────────────────────────────────────────────────────────
def wanted(kind, flags):
    if kind == "LP":
        return bool(flags & F_LP)
    if kind == "ALL":
        return bool(flags & (F_LP | F_EPR | F_BF | F_PP))
    if kind == "NEW":
        return bool(flags & F_NEW)
    return True                                     # BO: any watchlist day (buy-stop)


def simulate(kind, regime_sizing, tick, cand, cal, regime, earn, start_g):
    G = len(cal)
    cash, pos, orders, pending_exit = START_CASH, {}, [], set()
    equity = np.full(G, np.nan)
    trades = []
    counters = defaultdict(int)
    prev_eq = START_CASH

    def px(t, g, k):
        i = tick[t]["loc"][g]
        return tick[t][k][i] if i >= 0 else np.nan

    def last_close(t, g, default):
        i = tick[t]["loc"][:g + 1]
        i = i[i >= 0]
        v = tick[t]["cf"][i[-1]] if len(i) else np.nan
        return v if np.isfinite(v) else default

    def close_out(t, price, g, why, frac=1.0):
        nonlocal cash
        p = pos[t]
        n = p["shares"] if frac >= 1 else np.floor(p["shares"] * frac)
        if n <= 0:
            return
        cash += n * price * (1 - COST)
        p["pnl"] += n * (price - p["entry"]) - n * price * COST
        p["shares"] -= n
        if why.startswith("earn"):
            counters[why] += 1
        if p["shares"] <= 0:
            trades.append({"ticker": t, "kind": p["kind"], "entry_date": cal[p["g0"]], "exit_date": cal[g],
                           "days": g - p["g0"] + 1, "pnl": p["pnl"], "risk_$": p["risk_$"],
                           "R": p["pnl"] / p["risk_$"] if p["risk_$"] > 0 else np.nan,
                           "why": why, "no_earn_data": p["no_earn"]})
            del pos[t]
            pending_exit.discard(t)

    for g in range(start_g, G):
        # 1. open: sells flagged at the last close, then the new orders
        for t in list(pending_exit):
            o = px(t, g, "o")
            if np.isfinite(o):
                close_out(t, o, g, "trail")
        for od in orders:
            t = od["t"]
            if t in pos or len(pos) >= MAX_POS:
                continue
            o, h = px(t, g, "o"), px(t, g, "h")
            if not (np.isfinite(o) and o > 0):
                continue
            if od["bo"]:
                if not h > od["level"]:
                    continue
                e = max(o, od["level"])
            else:
                e = o
            s = od["stop"]
            if not np.isfinite(s) or e <= s or (e - s) / e * 100 < MIN_RISK_PCT:
                counters["skipped: entry at/near stop"] += 1
                continue
            n = np.floor(min(prev_eq * od["risk"] / (e - s), POS_CAP * prev_eq / e, cash / (e * (1 + COST))))
            if not np.isfinite(n) or n <= 0:
                counters["skipped: no cash"] += 1
                continue
            assert n * e <= POS_CAP * prev_eq + 1e-6 and len(pos) < MAX_POS
            cash -= n * e * (1 + COST)
            pos[t] = {"kind": od["why"], "g0": g, "entry": e, "stop": s, "R": e - s, "shares": n,
                      "armed": False, "pnl": -n * e * COST, "risk_$": n * (e - s),
                      "half_for": None, "no_earn": od["no_earn"], "today": True}
        orders = []
        # 2. intraday stops
        for t in list(pos):
            p = pos[t]
            lo = px(t, g, "l")
            if np.isfinite(lo) and lo < p["stop"]:
                o = px(t, g, "o")
                close_out(t, p["stop"] if (p["today"] or not np.isfinite(o)) else min(o, p["stop"]), g, "stop")
        # 3. close: data end, earnings, trail, arming
        for t in list(pos):
            p = pos[t]
            p["today"] = False
            c = px(t, g, "c")
            if not np.isfinite(c):
                continue
            if g >= tick[t]["last_g"] and g < G - 1:
                close_out(t, c, g, "data ended")
                continue
            ne = next_earn(earn, t, g + 1)
            if ne is not None and ne == g + 1 and p["half_for"] != ne:
                if (c - p["entry"]) / p["R"] >= CUSHION_R:
                    p["half_for"] = ne
                    close_out(t, c, g, "earnings: sold half", frac=0.5)
                else:
                    close_out(t, c, g, "earnings: sold all")
                    continue
            if t not in pos:
                continue
            if p["armed"] and c < px(t, g, "e20"):
                pending_exit.add(t)
            if not p["armed"] and px(t, g, "h") >= p["entry"] + p["R"]:
                p["armed"], p["stop"] = True, max(p["stop"], p["entry"])
        # 4. mark to market
        val = 0.0
        for t, p in pos.items():
            val += p["shares"] * last_close(t, g, p["entry"])
        equity[g] = prev_eq = cash + val
        assert cash >= -1e-6 and len(pos) <= MAX_POS and np.isfinite(prev_eq)
        # 5. new orders for tomorrow
        if g + 1 >= G:
            break
        free = MAX_POS - (len(pos) - len(pending_exit))
        reg = regime.get(cal[g], UNKNOWN_REGIME)
        risk = RISK.get(reg, RISK[UNKNOWN_REGIME]) if regime_sizing else 0.01
        for _, t, flags, i, liquid in cand.get(g, []):
            if free <= 0:
                break
            if t in pos or not wanted(kind, flags):
                continue
            if not liquid:
                counters["skipped: illiquid"] += 1
                continue
            ne = next_earn(earn, t, g + 1)
            if ne is not None and ne - (g + 1) < EARN_BLOCK:
                continue
            a = tick[t]
            orders.append({"t": t, "stop": a["lo5"][i], "level": a["hi5"][i], "bo": kind == "BO",
                           "risk": risk, "why": kind, "no_earn": t not in earn})
            free -= 1
    # self-check: the account's gain equals closed-trade P&L plus open P&L (costs included)
    open_pnl = 0.0
    for t, p in pos.items():
        open_pnl += p["pnl"] + p["shares"] * (last_close(t, g, p["entry"]) - p["entry"])
    closed = sum(x["pnl"] for x in trades)
    if abs(prev_eq - START_CASH - closed - open_pnl) > 1.0:
        raise RuntimeError(f"bookkeeping mismatch: {prev_eq - START_CASH:.2f} vs {closed + open_pnl:.2f}")
    counters["open at end"] = len(pos)
    return pd.Series(equity[start_g:], index=pd.Index(cal[start_g:])), pd.DataFrame(trades), counters


# ── metrics ──────────────────────────────────────────────────────────────
def metrics(eq):
    eq = eq.dropna()
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1 if years > 0 else np.nan
    peak = eq.cummax()
    dd = eq / peak - 1
    under, longest, run = dd < 0, 0, 0
    for u in under:
        run = run + 1 if u else 0
        longest = max(longest, run)
    monthly = eq.resample("ME").last().pct_change().dropna()
    yearly = eq.resample("YE").last()
    yearly = pd.concat([pd.Series([eq.iloc[0]], index=[eq.index[0]]), yearly]).pct_change().dropna()
    yearly.index = yearly.index.year
    return {"cagr": cagr, "maxdd": dd.min(), "worst_month": monthly.min() if len(monthly) else np.nan,
            "longest_under": longest, "yearly": yearly, "end": eq.iloc[-1]}


def pct(v, d=1):
    return "" if v is None or not np.isfinite(v) else f"{v * 100:.{d}f}%"


def main(argv):
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    first_day = pd.Timestamp(argv[0]) if argv and str(argv[0]).strip() else pd.Timestamp("2016-01-01")
    q_start = first_day - pd.Timedelta(days=H.WARMUP_DAYS)
    df = client.query(W.query_sql(f"{q_start:%Y-%m-%d}", f"{today:%Y-%m-%d}")).to_dataframe()
    n_rows = len(df)
    spy = (df[df["ticker"] == C.RS_LINE_BENCHMARK][["date", "close"]].assign(date=lambda x: pd.to_datetime(x["date"]))
           .drop_duplicates("date").set_index("date")["close"].astype(float).sort_index())
    cal = list(spy.index[spy.index >= q_start])
    start_g = int(np.searchsorted(np.asarray(cal, dtype="datetime64[ns]"), np.datetime64(first_day)))
    tick, cand = build_universe(df, cal, first_day)
    del df

    # breadth regime over the whole period, with the dashboard's own query and rules
    regime, warn = {}, []
    try:
        saved = C.DISPLAY_DAYS, C.Q1_LOOKBACK_DAYS
        C.DISPLAY_DAYS = (today - first_day).days + 10
        C.Q1_LOOKBACK_DAYS = C.DISPLAY_DAYS + C.WARMUP_DAYS + 400
        raw = client.query(BR.q1_sql(f"{today:%Y-%m-%d}")).to_dataframe()
        C.DISPLAY_DAYS, C.Q1_LOOKBACK_DAYS = saved
        raw, _ = BR.drop_partial_last_day(raw)
        b = BR.daily_breadth(raw)
        del raw
        reg = BR._confirm_regime(BR._classify_regime(b), C.REGIME_CONFIRM_DAYS)
        regime = dict(zip(pd.to_datetime(b["date"]), reg))
    except Exception as ex:
        warn.append(f"Regime lookup failed ({ex}); every day counted as {UNKNOWN_REGIME}.")
    try:
        e = client.query(f"""SELECT DISTINCT ticker, DATE(earnings_date) AS ed FROM `{H.EARNINGS_TABLE}`
                             WHERE earnings_date >= TIMESTAMP('{q_start:%Y-%m-%d}')""").to_dataframe()
    except Exception as ex:
        warn.append(f"Earnings lookup failed ({ex}); the earnings rules could not be applied.")
        e = None
    earn = earnings_index(e, cal)

    test_days = cal[start_g:]
    reg_counts = pd.Series([regime.get(d, "unknown") for d in test_days]).value_counts()
    spy_eq = spy.reindex(test_days) / spy.reindex(test_days).iloc[0] * START_CASH
    sm = metrics(spy_eq)

    results, yearly, monthly = [], {"SPY": sm["yearly"]}, {"SPY": spy_eq.resample("ME").last()}
    detail, no_top = [], []
    # signals the liquidity filter removes, per year and entry set (all candidate signal days)
    liq_rows = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for g, lst in cand.items():
        if g < start_g:
            continue
        yr = cal[g].year
        for _, _, flags, _, liquid in lst:
            for kind in KINDS:
                if wanted(kind, flags):
                    liq_rows[yr][kind][0] += 1
                    liq_rows[yr][kind][1] += 0 if liquid else 1
    liq_table = pd.DataFrame([{"year": yr, **{f"{k} removed": f"{v[k][1]:,} of {v[k][0]:,}"
                                               for k in KINDS}} for yr, v in sorted(liq_rows.items())])
    for kind in KINDS:
        for rsz in (True, False):
            name = f"{kind} {'regime' if rsz else 'flat 1%'}"
            eq, tr, cnt = simulate(kind, rsz, tick, cand, cal, regime, earn, start_g)
            m = metrics(eq)
            yearly[name], monthly[name] = m["yearly"], eq.resample("ME").last()
            pos_years = int((m["yearly"] > 0).sum())
            passed = (m["cagr"] > sm["cagr"] and m["maxdd"] >= sm["maxdd"]
                      and pos_years >= PASS_POSITIVE_YEARS)
            results.append({
                "portfolio": name, "end value": f"${m['end']:,.0f}", "CAGR": pct(m["cagr"]),
                "max drawdown": pct(m["maxdd"]), "worst month": pct(m["worst_month"]),
                "longest below high (days)": m["longest_under"],
                "positive years": f"{pos_years}/{len(m['yearly'])}",
                "passes bar": "yes" if passed else "no",
            })
            if len(tr):
                top = tr.loc[tr["pnl"].idxmax()]
                years_n = (eq.index[-1] - eq.index[0]).days / 365.25
                end_wo = m["end"] - max(top["pnl"], 0)
                no_top.append({"portfolio": name, "biggest winner": f"{top['ticker']} {top['entry_date']:%Y-%m}",
                               "its P&L": f"${top['pnl']:,.0f}", "share of total gain":
                               pct(top["pnl"] / (m["end"] - START_CASH)) if m["end"] > START_CASH else "",
                               "end value without it": f"${end_wo:,.0f}",
                               "CAGR without it (approx.)": pct((end_wo / START_CASH) ** (1 / years_n) - 1)
                               if end_wo > 0 else ""})
                big = tr.sort_values("pnl", ascending=False).head(3)
                detail.append({
                    "portfolio": name, "trades": len(tr), "per year": f"{len(tr) / max(len(test_days) / 252, 1):.0f}",
                    "win": pct((tr["pnl"] > 0).mean(), 0), "avg R": f"{tr['R'].mean():.2f}",
                    "median R": f"{tr['R'].median():.2f}", "avg days": f"{tr['days'].mean():.0f}",
                    "stops": int((tr["why"] == "stop").sum()), "trail exits": int((tr["why"] == "trail").sum()),
                    "earn: sold all": cnt.get("earnings: sold all", 0),
                    "earn: sold half": cnt.get("earnings: sold half", 0),
                    "no earnings data": int(tr["no_earn_data"].sum()),
                    "top 3 winners": ", ".join(f"{r.ticker} {r.entry_date:%Y-%m} ${r.pnl:,.0f}"
                                               for r in big.itertuples()),
                })
    results.insert(0, {"portfolio": "SPY buy & hold", "end value": f"${sm['end']:,.0f}", "CAGR": pct(sm["cagr"]),
                       "max drawdown": pct(sm["maxdd"]), "worst month": pct(sm["worst_month"]),
                       "longest below high (days)": sm["longest_under"],
                       "positive years": f"{int((sm['yearly'] > 0).sum())}/{len(sm['yearly'])}", "passes bar": ""})

    rep.section("Portfolio test", [
        f"{test_days[0].date()} → {test_days[-1].date()}: {len(test_days):,} trading days, {len(tick):,} stocks "
        f"ever on the watchlist ({n_rows:,} price rows incl. warm-up).",
        f"$100k, ≤ {MAX_POS} positions, ≤ {POS_CAP:.0%} each, pad stop, breakeven + EMA20 trail after +1R, "
        f"20-day avg dollar volume ≥ ${LIQ_MIN / 1e6:g}M, no entry within {EARN_BLOCK} trading days of earnings, before earnings sell half if ≥ {CUSHION_R:g}R "
        f"up else all, {COST:.1%} cost per side. Regime sizing 1% / 0.5% / 0.25%; flat = 1%.",
        "Pass bar (fixed in advance): CAGR above SPY, max drawdown no deeper than SPY, ≥ 7 positive years.",
        "Regime days: " + ", ".join(f"{k} {v}" for k, v in reg_counts.items()) + ".",
        f"Earnings dates known for {sum(1 for t in tick if t in earn):,} of {len(tick):,} stocks.",
        "Survivorship: older years mostly hold stocks that still exist, so 2016–2021 is flattered. "
        "SPY is price only (no dividends).",
        *warn,
    ])
    rep.table("Results", pd.DataFrame(results))
    yt = pd.DataFrame(yearly)
    rep.table("Return by year", yt.apply(lambda col: col.map(lambda v: pct(v))).reset_index(names="year"),
              max_rows=30)
    rep.table("Trades", pd.DataFrame(detail))
    rep.table("Without each portfolio's single biggest winner (approx.: end value minus that trade's P&L)",
              pd.DataFrame(no_top))
    rep.table(f"Signals removed by the liquidity filter (20-day avg dollar volume < ${LIQ_MIN / 1e6:g}M), "
              "per year: removed of all signal days", liq_table, max_rows=30)
    mt = pd.DataFrame(monthly)
    rep.table("Account value at each month end ($)",
              mt.apply(lambda col: col.map(lambda v: "" if not np.isfinite(v) else f"{v:,.0f}"))
              .reset_index(names="month").assign(month=lambda x: x["month"].dt.strftime("%Y-%m")),
              max_rows=200)
    rep.write()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
