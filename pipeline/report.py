"""Run report: printed to the log, and shown on the GitHub run page.

On GitHub Actions, `GITHUB_STEP_SUMMARY` points at a file whose Markdown is shown
on the run's summary page, and a line starting with `::warning::` becomes a yellow
warning on the run. Run locally, both just print.
"""
import os


class Report:
    def __init__(self):
        self.sections = []

    def section(self, title, lines=None):
        self.sections.append((title, list(lines or [])))
        print(f"\n== {title} ==")
        for line in lines or []:
            print("  " + line)

    def table(self, title, df, note=None, max_rows=50):
        lines = [note] if note else []
        if df is None or df.empty:
            lines.append("None.")
            self.section(title, lines)
            return
        cols = list(df.columns)
        md = ["| " + " | ".join(map(str, cols)) + " |",
              "|" + "---|" * len(cols)]
        for _, r in df.head(max_rows).iterrows():
            md.append("| " + " | ".join("" if v is None else str(v) for v in r.values) + " |")
        if len(df) > max_rows:
            md.append(f"\n…and {len(df) - max_rows} more.")
        self.section(title, lines + [""] + md)

    @staticmethod
    def warning(msg):
        print(f"::warning::{msg}" if os.environ.get("GITHUB_ACTIONS") else f"WARNING: {msg}")

    @staticmethod
    def error(msg):
        print(f"::error::{msg}" if os.environ.get("GITHUB_ACTIONS") else f"ERROR: {msg}")

    def write(self):
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if not path:
            return
        with open(path, "a", encoding="utf-8") as f:
            for title, lines in self.sections:
                f.write(f"### {title}\n\n")
                f.write("\n".join(lines) + "\n\n")
