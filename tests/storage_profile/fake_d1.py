"""A deliberately bounded D1-shaped fake; no service or buffering emulation."""
from pathlib import Path
import re
import sqlite3

from javdb.storage.d1_client import D1Cursor, D1PermanentError
from tests.storage_profile.controls import Controls
from tests.storage_profile.schema import TABLES, bootstrap


class StorageProfile:
    def __init__(self, root, batch_limit=50):
        if not isinstance(batch_limit, int) or not 1 <= batch_limit <= 50:
            raise ValueError("batch_limit must be an integer in 1..50")
        self.batch_limit = batch_limit
        self.controls = Controls()
        self.paths = {name: Path(root) / f"{name}.db" for name in TABLES}
        self._connections = []
        for name, path in self.paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                raise FileExistsError(path)
            bootstrap(path, name)

    def connect(self, logical_db):
        if logical_db not in self.paths:
            raise ValueError(f"Unknown logical database: {logical_db}")
        conn = FakeD1Connection(self, logical_db)
        self._connections.append(conn)
        return conn

    def close(self):
        for conn in self._connections:
            conn.close()
        self._connections.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeD1Connection:
    def __init__(self, profile, logical_db):
        self._profile = profile
        self.logical_db = logical_db
        self._conn = sqlite3.connect(profile.paths[logical_db], check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.row_factory = None  # Compatibility only: D1 always returns dicts.
        self.total_changes = 0

    def _request(self, statements):
        cursors = []
        for sql, _ in statements:
            clean = re.sub(r"/\*.*?\*/|--[^\n]*", "", sql, flags=re.S).strip()
            if not re.match(r"^(SELECT|INSERT|UPDATE|DELETE|REPLACE|WITH)\b", clean, re.I):
                if not re.fullmatch(r"PRAGMA (?:table_info|index_list|index_info)\(\w+\);?", clean, re.I):
                    raise D1PermanentError(f"unsupported profile SQL: {sql}")
        try:
            self._conn.execute("BEGIN")
            for sql, params in statements:
                self._profile.controls.hit("before_execute", logical_db=self.logical_db, sql=sql)
                cursor = self._conn.execute(sql, params)
                rows = [dict(row) for row in cursor.fetchall()] if cursor.description else []
                cursors.append(D1Cursor({"results": rows, "meta": {
                    "changes": max(cursor.rowcount, 0), "last_row_id": cursor.lastrowid,
                }}))
            self._conn.commit()
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise D1PermanentError(str(exc)) from exc
        except BaseException:
            self._conn.rollback()
            raise
        self.total_changes += sum(cursor.rowcount for cursor in cursors)
        # This checkpoint is deliberately OUTSIDE rollback handling. The request
        # has persisted even if its acknowledgement is lost.
        self._profile.controls.hit("after_persist", logical_db=self.logical_db,
                                   sql="\n".join(sql for sql, _ in statements))
        return cursors

    def execute(self, sql, params=()):
        return self._request([(sql, params)])[0]

    def batch_execute(self, statements, *, atomic=False):
        statements = list(statements)
        results = []
        limit = max(len(statements), 1) if atomic else self._profile.batch_limit
        for start in range(0, len(statements), limit):
            results.extend(self._request(statements[start:start + limit]))
        return results

    def executemany(self, sql, seq_of_params):
        cursors = self.batch_execute([(sql, params) for params in seq_of_params])
        return cursors[-1] if cursors else None

    def commit(self):
        return []

    def rollback(self):
        # Completed requests cannot be rolled back by the caller.
        return None

    def close(self):
        self._conn.close()
