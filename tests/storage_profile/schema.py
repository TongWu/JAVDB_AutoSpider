"""Bootstrap only the supported table subset from maintained D1 migrations.

The May 13 migrations rebuild existing tables. Empty fixtures need their target
DDL, not the historical copy/drop operations. No column definitions live here.
"""
from pathlib import Path
import re
import sqlite3

MIGRATIONS = Path(__file__).resolve().parents[2] / "javdb/migrations/d1"
TABLES = {
    "history": {"MovieHistory", "TorrentHistory", "PendingMovieHistoryWrites",
                "PendingTorrentHistoryWrites"},
    "reports": {"ReportSessions", "ReportMovies", "SpiderStats", "UploaderStats", "PikpakStats"},
    "operations": {"DedupRecords", "PikpakHistory", "InventoryAlignNoExactMatch"},
}
ADDITIONS = {
    "history": (),
    "reports": ("2026_05_29_add_pipeline_event.sql", "2026_06_03_add_reports_committed_at.sql",
                "2026_09_21_add_run_event_summary_idempotency.sql"),
    "operations": (),
}


def statements(source):
    """Split maintained SQL using SQLite's statement-completeness parser."""
    source = re.sub(r"--[^\n]*", "", source)
    pending = ""
    for char in source:
        pending += char
        if char == ";" and sqlite3.complete_statement(pending):
            yield pending.strip()
            pending = ""
    if pending.strip():
        raise ValueError("Incomplete migration statement")


def bootstrap(path, logical_db):
    source = MIGRATIONS / f"2026_05_13_session_id_to_text_{logical_db}.sql"
    wanted = TABLES[logical_db]
    created = set()
    with sqlite3.connect(path) as conn:
        for sql in statements(source.read_text()):
            table = re.match(r"CREATE TABLE (\w+)_new\s*\(", sql)
            index = re.match(r"CREATE (?:UNIQUE )?INDEX\b.*?\bON (\w+)\s*\(", sql, re.S)
            if table and table[1] in wanted:
                conn.execute(sql.replace(f"{table[1]}_new", table[1], 1))
                created.add(table[1])
            elif index and index[1] in wanted:
                conn.execute(sql)
        if created != wanted:
            raise ValueError(f"Missing migration DDL for {wanted - created}")
        for filename in ADDITIONS[logical_db]:
            conn.executescript((MIGRATIONS / filename).read_text())
    conn.close()
