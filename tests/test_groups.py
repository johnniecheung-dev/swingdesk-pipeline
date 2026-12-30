"""Group strength on made-up prices (no internet, no BigQuery)."""
import json, os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pipeline import config as C, groups as G

days = pd.bdate_range(end="2026-12-29", periods=180)
flat, up, down = np.full(180, 100.0), 100 * 1.004 ** np.arange(180), 100 * 0.996 ** np.arange(180)
turn = np.r_[down[:172], down[171] * 1.12 ** np.arange(1, 9)]              # falls, then jumps in the last 8 days
frames = []
def add(t, px, spec, sector="Technology", d=days, rs=50.0): frames.append(pd.DataFrame({"ticker": t, "date": d, "close": px, "rs_rating": rs, "sector": sector, "specialty": spec}))
add("SPY", flat, None, "Index")
for i in range(10): add(f"UP{i}", up * (1 + i / 100), "Rising", rs=None if i == 9 else 90.0 + i)
for i in range(8): add(f"DN{i}", down, "Falling", rs=None)
for i in range(8): add(f"TN{i}", turn, "Turning")
for i in range(5): add(f"HF{i}", up, "Half"); add(f"HG{i}", down, "Half")
for i in range(7): add(f"SM{i}", up, "Small")
add("NOSPEC", up, None); add("NEWIPO", up[:40], "Rising", d=days[-40:]); add("GONE", up[:-1], "Rising", d=days[:-1])
df = pd.concat(frames, ignore_index=True)
out, s = G.compute(df, "2026-12-29")
g = {r["name"]: r for r in out["groups"]}
assert set(g) == {"Rising", "Falling", "Turning", "Half"}, set(g)                 # under 8 stocks: left out
assert g["Rising"]["n"] == 10 and g["Rising"]["now"][:3] == [100, 100, 100] and g["Rising"]["score"] == 4   # new listing and stale stock left out
assert abs(g["Rising"]["now"][3] - round((1.004 ** 21 - 1) * 100, 1)) < 0.11
assert g["Falling"]["score"] == 0 and g["Falling"]["now"][:3] == [0, 0, 0]
assert g["Turning"]["score"] == 4 and g["Turning"]["wasScore"] == 0
assert g["Half"]["now"][:3] == [50, 50, 50] and g["Half"]["score"] <= 1
assert out["groups"][-1]["name"] == "Falling" and out["groups"][0]["score"] == 4
assert s["stocks without a specialty"] == 1 and s[f"groups under {C.GROUP_MIN_STOCKS} stocks (left out)"] == 1
assert len(g["Rising"]["stocks"]) == 10 and g["Rising"]["stocks"][0][2] == 1
assert g["Rising"]["rs"] == 94 and g["Falling"]["rs"] is None and g["Half"]["rs"] == 50     # median; stocks without RS skipped
json.dumps(out, allow_nan=False)
row = lambda name, score, now: {"name": name, "score": score, "now": now}      # order: score, 1 month vs SPY, percentages, name
rows = [row("Mixed", 3, [100, 100, 50, 30.0]), row("Broad", 4, [100, 85, 92, 4.7]), row("Strong", 4, [100, 82, 88, 10.8]),
        row("TieB", 4, [70, 70, 70, 4.7]), row("TieA", 4, [70, 70, 70, 4.7])]
assert [r["name"] for r in sorted(rows, key=G._order)] == ["Strong", "Broad", "TieA", "TieB", "Mixed"]

class Q:
    def __init__(self, d): self.d = d
    def to_dataframe(self):
        if isinstance(self.d, Exception): raise self.d
        return self.d
class Cl:
    def __init__(self, d): self.d = d
    def query(self, sql):
        assert not any(w in sql.upper() for w in ("INSERT ", "MERGE ", "DELETE ", "UPDATE ", "CREATE "))
        return Q(self.d)
files, lines, problem = G.refresh(Cl(df), pd.Timestamp("2026-12-29"))
assert list(files) == [G.FILE] and problem is None and json.loads(files[G.FILE])["asof"] == "2026-12-29"
for bad in (RuntimeError("quota"), df[df["ticker"] != "SPY"], df[df["date"] < "2026-12-29"], df.iloc[:0]):    # never stops the run
    files, lines, problem = G.refresh(Cl(bad), "2026-12-29")
    assert files == {} and problem and "not updated" in problem
print("GROUP STRENGTH CHECKS PASSED")
