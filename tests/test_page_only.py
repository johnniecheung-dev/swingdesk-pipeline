"""page-only publish against a small made-up website on this computer (no internet needed)."""
import functools, http.server, json, os, sys, tempfile, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pipeline import page_only as P

root = tempfile.mkdtemp()
def put(name, obj, js=False):
    p = os.path.join(root, name); os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(("window.WL=" if js else "") + json.dumps(obj) + (";" if js else ""))
days = ["2026-12-22", "2026-12-21"]
def site():
    put("data.json", {"breadth": [{"date": days[0]}]}); put("watchlist_data.js", {"asof": days[0]}, js=True)
    put("history/dates.json", {"dates": days, "live": days[0]}); put("history/sectors.json", {"dates": days[::-1]})
    for d in days: put(f"history/{d}.json", {"asof": d, "rows": [{"Ticker": f"T{i}"} for i in range(40)]})
    for i in range(39): put(f"charts/T{i}.json", {"d": []})      # T39 has no chart: allowed (under 5%)

class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=root))
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"

site(); files, s = P.collect(base, pause=0)
assert s == {"day": days[0], "days": 2, "charts": 39, "missing": ["charts/T39.json"]}, s
assert len(files) == 4 + 2 + 39 and files["data.json"] == open(os.path.join(root, "data.json")).read()

# group strength is optional: copied when it is from the same day, left out when missing or older
put("history/groups.json", {"asof": days[0], "groups": []}); files, _ = P.collect(base, pause=0); assert P.GROUPS in files
put("history/groups.json", {"asof": days[1], "groups": []}); files, _ = P.collect(base, pause=0); assert P.GROUPS not in files
os.remove(os.path.join(root, "history/groups.json"))
put("history/momentum.json", {"asof": days[0]}); files, _ = P.collect(base, pause=0); assert P.MOMENTUM in files and P.GROUPS not in files
put("history/momentum.json", {"asof": days[0], "size": {"50": {"lists": [{"rows": [{"t": "OLD"}]}, {"rows": [{"t": x} for x in ("T1", "NEW", "GONE")]}]}}})
put("charts/NEW.json", {"d": []}); files, s = P.collect(base, pause=0)     # a listed stock that never was on the watchlist keeps its chart
assert "charts/NEW.json" in files and "charts/GONE.json" not in files and s["missing"] == ["charts/T39.json"]; os.remove(os.path.join(root, "charts/NEW.json"))
put("history/momentum.json", {"asof": days[1]}); files, _ = P.collect(base, pause=0); assert P.MOMENTUM not in files
os.remove(os.path.join(root, "history/momentum.json"))

def stops(why, change):
    site(); change()
    out = tempfile.mkdtemp(); P.SITE_DIR = out; os.environ["SITE_URL"] = base; os.environ.pop("GITHUB_STEP_SUMMARY", None)
    assert P.main() == 1, why
    assert os.listdir(out) == [], f"{why}: files were written"
rm = lambda n: os.remove(os.path.join(root, n))
stops("missing data.json", lambda: rm("data.json"))
stops("missing history day", lambda: rm(f"history/{days[1]}.json"))
stops("different days", lambda: put("watchlist_data.js", {"asof": days[1]}, js=True))
stops("many charts missing", lambda: [rm(f"charts/T{i}.json") for i in range(5)])
stops("broken chart file", lambda: open(os.path.join(root, "charts/T1.json"), "w").write("{"))
print("PAGE-ONLY CHECKS PASSED")
