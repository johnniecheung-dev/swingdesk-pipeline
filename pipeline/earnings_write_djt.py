"""One-off WRITE to historical_earnings, DJT only, approved by the owner on 2026-12-24.

  python -m pipeline.earnings_write_djt

Yahoo has none of these reports; the dates come from the company's releases and filings. Dates only, no EPS.
1. Copies the table to historical_earnings_backup_20261224_djt (never overwrites an existing backup).
2. In one transaction: moves DJT's 2025-08-15 row to 2025-08-01 (the real report day) and adds the dates in ADD.
   Any unexpected count undoes everything. A second run stops, because the table no longer looks as it did.
"""
import sys

from . import config as C
from . import earnings_coverage as E
from .report import Report

TABLE = E.EARNINGS_TABLE
BACKUP = f"{TABLE}_backup_20261224_djt"
WRONG, RIGHT = "2025-08-15", "2025-08-01"
ADD = ["2024-05-20", "2024-08-09", "2024-11-05", "2025-02-14", "2025-05-09",
       "2025-11-07", "2026-02-27", "2026-05-08", "2026-08-10", "2026-11-09"]
MOVE_SQL = f"""
UPDATE `{TABLE}` SET earnings_date = TIMESTAMP_SUB(earnings_date, INTERVAL 14 DAY)
WHERE ticker = 'DJT' AND DATE(earnings_date) = '{WRONG}'"""
ADD_SQL = f"""
INSERT INTO `{TABLE}` (ticker, earnings_date)
SELECT 'DJT', TIMESTAMP(CONCAT(d, ' 16:00:00'), 'America/New_York') FROM UNNEST({ADD!r}) AS d"""


def script(rows, djt):
    return ";\n".join([
        "BEGIN TRANSACTION", MOVE_SQL, ADD_SQL,
        f"ASSERT (SELECT COUNT(*) FROM `{TABLE}`) = {rows + len(ADD)} AS 'Unexpected row count: nothing was changed'",
        f"ASSERT (SELECT COUNT(*) FROM `{TABLE}` WHERE ticker = 'DJT') = {djt + len(ADD)} AS 'Unexpected DJT count: nothing was changed'",
        "COMMIT TRANSACTION"]) + ";"


def main(argv):
    from google.api_core.exceptions import NotFound
    from google.cloud import bigquery
    client = bigquery.Client(project=C.PROJECT)
    rep = Report()
    count = lambda t, w="TRUE": int(client.query(f"SELECT COUNT(*) AS n FROM `{t}` WHERE {w}").to_dataframe()["n"].iloc[0])   # noqa: E731
    stored = lambda t: client.query(f"SELECT DATE(earnings_date) AS ed, eps_estimate, reported_eps, surprise_pct FROM `{t}` "   # noqa: E731
                                    "WHERE ticker = 'DJT' ORDER BY earnings_date").to_dataframe()
    before, rows = stored(TABLE), count(TABLE)
    days = [str(d)[:10] for d in before["ed"]]
    if days.count(WRONG) != 1 or set(days) & set(ADD + [RIGHT]):
        rep.error(f"DJT's stored dates are not as expected ({', '.join(days)}). Stopped; nothing was changed.")
        return 1
    try:
        client.get_table(BACKUP)
    except NotFound:
        client.query(f"CREATE TABLE `{BACKUP}` COPY `{TABLE}`").result()
    if count(BACKUP) != rows:
        rep.error(f"The backup does not have {rows:,} rows. Stopped; nothing was changed.")
        return 1
    client.query(script(rows, len(before))).result()

    after = stored(TABLE)
    got = [str(d)[:10] for d in after["ed"]]
    others = "IFNULL(ticker, '') != 'DJT'"
    checks = {"row count": count(TABLE) == rows + len(ADD),
              "DJT's dates are the approved ones": got == sorted([RIGHT if d == WRONG else d for d in days] + ADD),
              "same number of rows for all other stocks": count(TABLE, others) == count(BACKUP, others)}
    rep.section("historical_earnings: DJT", [
        f"Rows: {rows:,} before, {count(TABLE):,} now. {WRONG} moved to {RIGHT}; {len(ADD)} dates added.",
        f"Backup: {BACKUP} ({count(BACKUP):,} rows).", *[f"{'ok' if ok else 'FAILED'}: {k}" for k, ok in checks.items()]])
    rep.table("DJT now", after.astype(str))
    rep.write()
    if not all(checks.values()):
        rep.error("A check failed after the write. The backup holds the table as it was.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
