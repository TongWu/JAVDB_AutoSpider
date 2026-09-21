"""Scheduled deterministic fault matrix, including failures across chunk limits."""
import pytest

from tests.storage_profile.controls import InjectedFailure
from tests.storage_profile.fake_d1 import StorageProfile

pytestmark = pytest.mark.storage_extended


@pytest.mark.parametrize("limit", [1, 2, 7, 25, 50])
@pytest.mark.parametrize("offset", [0, 1, 2, 3])
@pytest.mark.parametrize("point", ["before_execute", "after_persist"])
def test_bounded_failure_matrix(tmp_path, limit, offset, point):
    with StorageProfile(tmp_path, batch_limit=limit) as profile:
        conn = profile.connect("reports")
        target = limit + offset
        statements = [
            (f"INSERT INTO RunEventSummary VALUES ('s{i}', 'RunStarted', 1) /* item:{i} */", [])
            for i in range(limit * 2 + 4)
        ]

        def fail(**context):
            raise InjectedFailure(f"{point} at item {target}")

        profile.controls.once(point, fail, logical_db="reports", sql_contains=f"/* item:{target} */")
        with pytest.raises(InjectedFailure, match=point):
            conn.batch_execute(statements)
        conn.rollback()
        # Before execution loses its entire chunk; lost acknowledgement retains it.
        complete = (target // limit + (point == "after_persist")) * limit
        complete = min(complete, len(statements))
        rows = profile.connect("reports").execute(
            "SELECT session_id FROM RunEventSummary").fetchall()
        assert {r["session_id"] for r in rows} == {f"s{i}" for i in range(complete)}
