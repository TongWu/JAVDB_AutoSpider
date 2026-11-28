import sqlite3

import pytest

from javdb.ops.reconcile.models import AcquisitionOutcomeRecord
from javdb.storage.repos.acquisition_outcome_repo import AcquisitionOutcomeRepo


@pytest.fixture
def conn(acquisition_outcome_conn):
    return acquisition_outcome_conn


def test_upsert_then_get(conn):
    repo = AcquisitionOutcomeRepo(conn)
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="queued"))
    got = repo.get("h1")
    assert got.qb_hash == "h1"
    assert got.state == "queued"


def test_upsert_is_idempotent_on_hash(conn):
    repo = AcquisitionOutcomeRepo(conn)
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="queued"))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="downloading"))
    assert repo.get("h1").state == "downloading"
    assert conn.execute("SELECT COUNT(*) FROM AcquisitionOutcome").fetchone()[0] == 1


def test_upsert_preserves_existing_terminal_timestamps_when_partial_record_has_none(conn):
    repo = AcquisitionOutcomeRepo(conn)
    repo.upsert(
        AcquisitionOutcomeRecord(
            qb_hash="h1",
            href="/v/1",
            state="completed",
            completed_at="2026-05-30T01:00:00Z",
            landed_at="2026-05-30T02:00:00Z",
        )
    )

    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="queued"))

    got = repo.get("h1")
    assert got.state == "queued"
    assert got.completed_at == "2026-05-30T01:00:00Z"
    assert got.landed_at == "2026-05-30T02:00:00Z"


def test_mark_state_updates_existing(conn):
    repo = AcquisitionOutcomeRepo(conn)
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="queued"))
    repo.mark_state("h1", "completed", completed_at="t2", last_seen_at="t2")
    got = repo.get("h1")
    assert got.state == "completed"
    assert got.completed_at == "t2"


def test_mark_state_inserts_minimal_when_absent(conn):
    repo = AcquisitionOutcomeRepo(conn)
    repo.mark_state("orphan", "completed", completed_at="t2", last_seen_at="t2")
    got = repo.get("orphan")
    assert got.state == "completed"
    assert got.href == ""


def test_list_active_excludes_terminal(conn):
    repo = AcquisitionOutcomeRepo(conn)
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="a", state="queued"))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="b", state="downloading"))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="c", state="stalled"))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="d", state="in_library"))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="e", state="completed"))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="f", state="failed"))
    # Moved to PikPak (BFR-052): terminal, so never walked to stalled/failed.
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="g", state="offloaded"))
    active = {r.qb_hash for r in repo.list_active()}
    assert active == {"a", "b", "c"}


# BFR-052: an existing SQLite mirror carries the old state CHECK; init_db must
# rebuild it so the bridge's 'offloaded' writes are accepted, keeping every row.
def test_sqlite_mirror_rebuild_allows_offloaded():
    import sqlite3
    from pathlib import Path

    from javdb.storage.db._db_migrations import _ensure_acquisition_outcome_offloaded_state

    d1 = Path(__file__).resolve().parents[2] / "javdb" / "migrations" / "d1"
    old = sqlite3.connect(":memory:")
    for name in ("2026_05_29_add_acquisition_outcome.sql",
                 "2026_08_09_add_acquisition_state_changed_at.sql"):
        old.executescript((d1 / name).read_text(encoding="utf-8"))
    old.execute("INSERT INTO AcquisitionOutcome (qb_hash, video_code, state) VALUES ('h1', 'A-1', 'queued')")
    with pytest.raises(sqlite3.IntegrityError):
        old.execute("UPDATE AcquisitionOutcome SET state='offloaded'")

    _ensure_acquisition_outcome_offloaded_state(old)
    _ensure_acquisition_outcome_offloaded_state(old)  # idempotent

    repo = AcquisitionOutcomeRepo(old)
    assert repo.get("h1").video_code == "A-1"
    repo.mark_state("h1", "offloaded")
    assert repo.get("h1").state == "offloaded"


class _RetriedWriteConn:
    """Lands each write, then reports the D1 retry's zero-row result."""

    def __init__(self, conn):
        self._conn = conn
        conn.row_factory = sqlite3.Row

    def execute(self, sql, params=()):
        cur = self._conn.execute(sql, params)
        if not sql.lstrip().startswith("INSERT"):
            return cur
        retry = self._conn.execute(sql, params)

        class _Cursor:
            rowcount = retry.rowcount
            response_retried = True

        return _Cursor()


def test_cas_write_whose_d1_response_was_retried_still_reports_written(conn):
    conn.execute(
        "INSERT INTO AcquisitionOutcome (qb_hash, href, state) VALUES ('h1', '/v/1', 'downloading')"
    )
    repo = AcquisitionOutcomeRepo(_RetriedWriteConn(conn))

    assert repo.mark_state("h1", "completed", expected_state="downloading") is True
    assert repo.upsert(
        AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="failed"),
        expected_state="completed",
        expected_last_seen_at=repo.get("h1").last_seen_at,
    ) is True
    # A genuine compare-and-set miss is still reported as not written.
    assert repo.mark_state("h1", "completed", expected_state="downloading") is False



def test_mark_state_keep_states_leaves_those_rows_untouched(conn):
    repo = AcquisitionOutcomeRepo(conn)
    conn.execute(
        "INSERT INTO AcquisitionOutcome (qb_hash, href, state, last_seen_at, state_changed_at)"
        " VALUES ('h1', '/v/1', 'offloaded', 't0', 't0'),"
        " ('h2', '/v/2', 'downloading', 't0', 't0')"
    )
    keep = ("offloaded", "in_library")

    assert repo.mark_state("h1", "completed", completed_at="t1", keep_states=keep) is False
    assert repo.mark_state("h2", "completed", completed_at="t1", keep_states=keep) is True
    assert repo.mark_state("h3", "completed", completed_at="t1", keep_states=keep) is True
    h1 = repo.get("h1")
    assert (h1.state, h1.completed_at, h1.last_seen_at, h1.state_changed_at) == (
        "offloaded", None, "t0", "t0")
    assert repo.get("h2").state == repo.get("h3").state == "completed"


def test_retried_upsert_that_missed_a_revoked_completed_at_reports_not_written(conn):
    # run() saw a 'downloading' row with completed_at set; a revoke then cleared
    # completed_at without changing state. The state-only read-back after a
    # retried D1 response must not count the missed write as landed.
    conn.execute(
        "INSERT INTO AcquisitionOutcome (qb_hash, href, state, completed_at)"
        " VALUES ('h1', '/v/1', 'downloading', NULL)"
    )
    repo = AcquisitionOutcomeRepo(_RetriedWriteConn(conn))

    assert repo.upsert(
        AcquisitionOutcomeRecord(
            qb_hash="h1", href="/v/1", state="downloading",
            completed_at="2026-01-01T00:00:00Z",
        ),
        expected_state="downloading",
        expected_completed_at="2026-01-01T00:00:00Z",
    ) is False
    assert repo.get("h1").completed_at is None

# A rebuild that fails part-way (here the RENAME, after the DROP) must roll
# back as one unit: original table and rows intact, no stray temp table, and
# the next init can retry.
def test_sqlite_mirror_rebuild_failure_rolls_back_and_can_retry():
    import sqlite3
    from pathlib import Path

    from javdb.storage.db._db_migrations import _ensure_acquisition_outcome_offloaded_state

    d1 = Path(__file__).resolve().parents[2] / "javdb" / "migrations" / "d1"
    old = sqlite3.connect(":memory:")
    for name in ("2026_05_29_add_acquisition_outcome.sql",
                 "2026_08_09_add_acquisition_state_changed_at.sql"):
        old.executescript((d1 / name).read_text(encoding="utf-8"))
    old.execute("INSERT INTO AcquisitionOutcome (qb_hash, video_code, state) VALUES ('h1', 'A-1', 'queued')")
    old.commit()
    # The view makes ALTER ... RENAME fail once AcquisitionOutcome is dropped.
    old.execute("CREATE VIEW v_acq AS SELECT qb_hash FROM AcquisitionOutcome")

    with pytest.raises(sqlite3.OperationalError):
        _ensure_acquisition_outcome_offloaded_state(old)

    tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"AcquisitionOutcome"}
    assert AcquisitionOutcomeRepo(old).get("h1").video_code == "A-1"

    old.execute("DROP VIEW v_acq")
    _ensure_acquisition_outcome_offloaded_state(old)
    AcquisitionOutcomeRepo(old).mark_state("h1", "offloaded")
    assert AcquisitionOutcomeRepo(old).get("h1").state == "offloaded"


def test_insert_only_leaves_an_existing_row_and_rejects_a_cas(conn):
    repo = AcquisitionOutcomeRepo(conn)
    assert repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", state="completed"), insert_only=True)
    assert not repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", state="queued"), insert_only=True)
    assert repo.get("h1").state == "completed"
    # A matching compare-and-set would update the row, so the combination is refused.
    with pytest.raises(ValueError):
        repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", state="queued"),
                    insert_only=True, expected_state="completed")
    assert repo.get("h1").state == "completed"


class _D1ReadsDown:
    """A DualConnection whose D1 reads fail: plain reads fall back to the SQLite mirror."""
    d1_failure_count = 0

    def __init__(self, mirror):
        self._mirror = mirror

    def execute(self, sql, params=()):
        return self._mirror.execute(sql, params)

    def execute_authoritative(self, sql, params=()):
        raise RuntimeError("D1 unreachable")


def test_has_completed_since_never_answers_from_the_mirror(conn):
    """Dual mode: a stale mirror completion must not release a dedup purge (BFR-052)."""
    AcquisitionOutcomeRepo(conn).upsert(AcquisitionOutcomeRecord(
        qb_hash="h1", video_code="ABC-123", category="subtitle", state="completed",
        queued_at="2026-11-20T12:05:00Z", completed_at="2026-11-21T00:00:00Z"))
    repo = AcquisitionOutcomeRepo(_D1ReadsDown(conn))
    with pytest.raises(RuntimeError, match="D1 unreachable"):
        repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T00:00:00")


def test_revoke_completion_raises_when_d1_cannot_be_read(conn):
    """The row lives only on D1: a mirror miss must not count as a landed revoke."""
    repo = AcquisitionOutcomeRepo(_D1ReadsDown(conn))
    with pytest.raises(RuntimeError, match="D1 unreachable"):
        repo.revoke_completion("h1", "2026-11-22T00:00:00Z")


@pytest.mark.parametrize("state, read", [
    ("downloading", lambda r: r.list_active()),
    ("failed", lambda r: r.list_failed()),
    ("queued", lambda r: r.list_pending_landing()),
    ("completed", lambda r: r.list_credentialed(["h1"])),
], ids=["list_active", "list_failed", "list_pending_landing", "list_credentialed"])
def test_decision_list_reads_never_fall_back_to_the_mirror(conn, state, read):
    """Reconcile writes D1 from these lists, so mirror rows must never feed them."""
    AcquisitionOutcomeRepo(conn).upsert(AcquisitionOutcomeRecord(
        qb_hash="h1", video_code="ABC-123", state=state))
    repo = AcquisitionOutcomeRepo(_D1ReadsDown(conn))
    with pytest.raises(RuntimeError, match="D1 unreachable"):
        read(repo)
