"""Unit tests for the X3 hybrid D1/SQLite rollback machinery.

Covers:
  * ReportSessions.Status lifecycle (in_progress → committed / failed)
  * `db_find_in_progress_sessions` lookup window
  * `db_mark_session_committed` idempotency
  * `db_rollback_session` reports-scope deletes everything but committed rows
  * `db_rollback_session` operations-scope deletes session-tagged rows in
    DedupRecords / InventoryAlignNoExactMatch (PikpakHistory is kept) and drops
    the per-session RcloneInventory staging table
  * Rclone staging-then-swap atomicity (open / append / swap / drop)
  * Refusal to roll back ``Status='committed'`` sessions without ``force=True``
  * Dry-run mode reports counts without mutating any table
  * Scope filtering (`reports` / `operations` / `history`) only touches its
    own DB
"""

from __future__ import annotations

import argparse

import pytest

from javdb.storage.db import (
    get_db,
    SESSION_ID_PATTERN as _SESSION_ID_PATTERN,
)
from javdb.storage.db._db_reports import (
    db_create_report_session, db_mark_session_committed, db_mark_session_failed,
    db_begin_finalize_session, db_finish_commit_session,
    db_find_in_progress_sessions, db_count_in_progress_sessions_for_run,
    db_find_sessions_by_run,
)
from javdb.storage.db._db_rollback import (
    db_rollback_session, _session_id_to_identifier_suffix,
)
from javdb.storage.db._db_operations import (
    db_replace_rclone_inventory, db_append_dedup_record, db_mark_records_deleted,
    db_append_pikpak_history, db_upsert_align_no_exact_match,
    db_open_rclone_staging, db_append_rclone_staging, db_swap_rclone_inventory,
    db_merge_rclone_inventory_from_stage, db_drop_rclone_staging,
)
import javdb.storage.rollback.core as rollback_core


# ── helpers ──────────────────────────────────────────────────────────────


def _create_session(status: str = "in_progress", *, when: str | None = None) -> int:
    sid = db_create_report_session(
        report_type="DailyReport",
        report_date="2026-05-04",
        csv_filename="test.csv",
        created_at=when,
    )
    if status != "in_progress":
        with get_db() as conn:
            conn.execute(
                "UPDATE ReportSessions SET Status=? WHERE Id=?",
                (status, sid),
            )
    return sid



# ── Status lifecycle ─────────────────────────────────────────────────────


class TestSessionStatusLifecycle:
    def test_create_starts_in_progress(self):
        sid = _create_session()
        with get_db() as conn:
            row = conn.execute(
                "SELECT Status FROM ReportSessions WHERE Id=?", (sid,)
            ).fetchone()
        assert row["Status"] == "in_progress"

    def test_mark_committed_flips_status(self):
        sid = _create_session()
        n = db_mark_session_committed(sid)
        assert n == 1
        with get_db() as conn:
            row = conn.execute(
                "SELECT Status, CommittedAt FROM ReportSessions WHERE Id=?", (sid,)
            ).fetchone()
        assert row["Status"] == "committed"
        assert row["CommittedAt"] is not None
        with get_db() as conn:
            duration = conn.execute(
                "SELECT julianday(CommittedAt) - julianday(DateTimeCreated) AS d "
                "FROM ReportSessions WHERE Id=?",
                (sid,),
            ).fetchone()["d"]
        assert duration is not None

    def test_mark_committed_idempotent(self):
        sid = _create_session()
        db_mark_session_committed(sid)
        with get_db() as conn:
            conn.execute(
                "UPDATE ReportSessions SET CommittedAt=? WHERE Id=?",
                ("2000-01-01T00:00:00.000Z", sid),
            )
        n = db_mark_session_committed(sid)
        assert n == 0  # nothing changed second time
        with get_db() as conn:
            row = conn.execute(
                "SELECT CommittedAt FROM ReportSessions WHERE Id=?", (sid,)
            ).fetchone()
        assert row["CommittedAt"] == "2000-01-01T00:00:00.000Z"

    def test_finish_commit_sets_committed_at_and_is_idempotent(self):
        sid = _create_session()
        assert db_begin_finalize_session(sid) == 1
        assert db_finish_commit_session(sid) == 1
        with get_db() as conn:
            row = conn.execute(
                "SELECT Status, CommittedAt FROM ReportSessions WHERE Id=?", (sid,)
            ).fetchone()
        assert row["Status"] == "committed"
        assert row["CommittedAt"] is not None

        with get_db() as conn:
            conn.execute(
                "UPDATE ReportSessions SET CommittedAt=? WHERE Id=?",
                ("2000-01-01T00:00:00.000Z", sid),
            )
        assert db_finish_commit_session(sid) == 0
        with get_db() as conn:
            row = conn.execute(
                "SELECT CommittedAt FROM ReportSessions WHERE Id=?", (sid,)
            ).fetchone()
        assert row["CommittedAt"] == "2000-01-01T00:00:00.000Z"

    def test_mark_failed(self):
        sid = _create_session()
        n = db_mark_session_failed(sid)
        assert n == 1
        with get_db() as conn:
            row = conn.execute(
                "SELECT Status FROM ReportSessions WHERE Id=?", (sid,)
            ).fetchone()
        assert row["Status"] == "failed"

    def test_transition_committed_to_failed_blocked_against_real_db(self):
        """Bug-fix proof (ADR-019): the committed→failed corruption edge is
        now refused end-to-end against a real ReportSessions row.

        Before SessionLifecycle centralised legality, the loose
        ``db_mark_session_failed`` SQL ``WHERE`` clause would silently flip a
        successfully committed session to ``failed``. Routing every status
        write through :func:`transition` makes that edge raise.
        """
        from javdb.storage.sessions.lifecycle import (
            transition,
            IllegalTransition,
        )

        sid = _create_session(status="committed")
        with pytest.raises(IllegalTransition):
            transition(sid, "failed")
        # The committed row is untouched — no silent corruption.
        with get_db() as conn:
            row = conn.execute(
                "SELECT Status FROM ReportSessions WHERE Id=?", (sid,)
            ).fetchone()
        assert row["Status"] == "committed"


# ── In-progress lookup ───────────────────────────────────────────────────


class TestFindInProgressSessions:
    def test_returns_only_in_progress(self):
        a = _create_session()
        b = _create_session()
        c = _create_session()
        db_mark_session_committed(b)

        ids = db_find_in_progress_sessions()
        assert a in ids
        assert c in ids
        assert b not in ids

    def test_since_filter(self):
        old = _create_session(when="2026-04-30 10:00:00")
        new = _create_session(when="2026-05-04 19:30:00")

        ids = db_find_in_progress_sessions(since="2026-05-04 00:00:00")
        assert new in ids
        assert old not in ids


# ── Rollback CLI target resolution ───────────────────────────────────────


class TestRollbackCliTargetResolution:
    def test_session_id_only_skips_in_progress_lookup(self, monkeypatch):
        def fail_lookup(*_args, **_kwargs):
            raise AssertionError("lookup should not run for --session-id alone")

        monkeypatch.setattr(
            rollback_core, "find_window_sessions", fail_lookup,
        )
        args = argparse.Namespace(
            session_id=42,
            run_id=None,
            attempt=None,
            run_started_at=None,
            include_orphaned=False,
        )

        assert rollback_core._resolve_target_sessions(args, None) == [42]

    def test_window_scan_requires_include_orphaned(self, monkeypatch):
        def fail_lookup(*_args, **_kwargs):
            raise AssertionError(
                "window scan must NOT run by default; only with --include-orphaned"
            )

        monkeypatch.setattr(
            rollback_core, "find_window_sessions", fail_lookup,
        )
        args = argparse.Namespace(
            session_id=42,
            run_id=None,
            attempt=None,
            run_started_at="2026-05-04T19:30:00Z",
            include_orphaned=False,
        )

        # Default: only the explicit session id, no expansion.
        assert rollback_core._resolve_target_sessions(
            args, "2026-05-04 19:30:00",
        ) == [42]

    def test_include_orphaned_unions_window_sessions(self, monkeypatch):
        captured = {}

        def fake_lookup(since, *, raise_on_error=False):
            captured["since"] = since
            return [7, 42]

        monkeypatch.setattr(
            rollback_core, "find_window_sessions", fake_lookup,
        )
        args = argparse.Namespace(
            session_id=42,
            run_id=None,
            attempt=None,
            run_started_at="2026-05-04T19:30:00Z",
            include_orphaned=True,
        )

        assert rollback_core._resolve_target_sessions(
            args, "2026-05-04 19:30:00",
        ) == [7, 42]
        assert captured["since"] == "2026-05-04 19:30:00"

    def test_run_id_resolution_unions_with_session_id(self, monkeypatch):
        monkeypatch.setattr(
            rollback_core,
            "find_run_sessions",
            lambda run_id, attempt: [101, 102],
        )
        monkeypatch.setattr(
            rollback_core,
            "find_window_sessions",
            lambda *args, **kwargs: pytest.fail(
                "window scan must not run when run-id yielded targets"
            ),
        )

        args = argparse.Namespace(
            session_id=42,
            run_id="r-test",
            attempt="3",
            run_started_at=None,
            include_orphaned=False,
        )

        assert rollback_core._resolve_target_sessions(args, None) == [
            42, 101, 102,
        ]

    @staticmethod
    def _patch_window_with_identities(monkeypatch, identities):
        from javdb.storage.repos.session_lifecycle_repo import (
            SessionLifecycleRepo,
        )

        monkeypatch.setattr(
            rollback_core, "find_run_sessions", lambda run_id, attempt: [],
        )
        monkeypatch.setattr(
            rollback_core,
            "find_window_sessions",
            lambda since, **_kw: list(identities),
        )
        monkeypatch.setattr(
            SessionLifecycleRepo,
            "get_session_run_identity",
            lambda self, sid: identities[sid],
        )

    def test_implicit_window_fallback_skips_other_runs_sessions(
        self, monkeypatch,
    ):
        """cleanup-on-failure of run X must not roll back a concurrent run's
        live in_progress session just because the RunId lookup came back
        empty and the window fallback kicked in."""
        self._patch_window_with_identities(monkeypatch, {
            "other-run": ("999", 1),
            "orphan-null": (None, None),
            "orphan-empty": ("  ", None),
            "own-attempt": ("12345", 2),
            "own-old-attempt": ("12345", 1),
            # Same RunId but no recorded attempt: --attempt 2 cannot prove it is ours.
            "own-unknown-attempt": ("12345", None),
        })
        args = argparse.Namespace(
            session_id=None,
            run_id="12345",
            attempt=2,
            run_started_at="2026-05-04T19:30:00Z",
            include_orphaned=False,
        )

        assert rollback_core._resolve_target_sessions(
            args, "2026-05-04 19:30:00",
        ) == ["own-attempt"]

    def test_implicit_window_fallback_without_attempt_skips_runid_less(
        self, monkeypatch,
    ):
        self._patch_window_with_identities(monkeypatch, {
            "own-a1": ("12345", 1),
            "orphan-null": (None, None),
        })
        args = argparse.Namespace(
            session_id=None,
            run_id="12345",
            attempt=None,
            run_started_at="2026-05-04T19:30:00Z",
            include_orphaned=False,
        )

        assert rollback_core._resolve_target_sessions(
            args, "2026-05-04 19:30:00",
        ) == ["own-a1"]

    def test_window_fallback_without_run_id_is_unfiltered(self, monkeypatch):
        """A pure --run-started-at sweep has no run identity to filter by."""
        from javdb.storage.repos.session_lifecycle_repo import (
            SessionLifecycleRepo,
        )

        self._patch_window_with_identities(monkeypatch, {
            "other-run": ("999", 1),
            "orphan-null": (None, None),
        })
        monkeypatch.setattr(
            SessionLifecycleRepo,
            "get_session_run_identity",
            lambda self, sid: pytest.fail("window must not be filtered"),
        )
        args = argparse.Namespace(
            session_id=None,
            run_id=None,
            attempt=None,
            run_started_at="2026-05-04T19:30:00Z",
            include_orphaned=False,
        )

        assert rollback_core._resolve_target_sessions(
            args, "2026-05-04 19:30:00",
        ) == ["orphan-null", "other-run"]

    def test_include_orphaned_keeps_unfiltered_window_with_run_id(
        self, monkeypatch,
    ):
        self._patch_window_with_identities(monkeypatch, {
            "other-run": ("999", 1),
            "orphan-null": (None, None),
        })
        args = argparse.Namespace(
            session_id=None,
            run_id="12345",
            attempt=2,
            run_started_at="2026-05-04T19:30:00Z",
            include_orphaned=True,
        )

        assert rollback_core._resolve_target_sessions(
            args, "2026-05-04 19:30:00",
        ) == ["orphan-null", "other-run"]

    def test_window_scan_db_error_propagates_as_exit_3(self, monkeypatch):
        """A transient DB error during the window-scan fallback must
        bubble up as exit-3 (the documented "could not connect" code),
        not be silently downgraded to a "nothing to clean up, exit 0"
        success.

        Regression for the PR #40 review finding: ``find_window_sessions``
        used to swallow exceptions universally; rollback now opts into
        ``raise_on_error=True`` so its main() try/except still catches
        the failure and returns 3.
        """
        from apps.cli.db import rollback as rollback_cli

        monkeypatch.setattr(rollback_cli, "init_db", lambda: None)
        monkeypatch.setattr(rollback_cli, "close_db", lambda: None)
        def boom(*_a, **_kw):
            raise RuntimeError("DB hiccup")

        monkeypatch.setattr(rollback_core, "find_window_sessions", boom)

        rc = rollback_cli.main([
            "--run-started-at", "2026-05-04T19:30:00Z",
            "--include-orphaned",
        ])
        assert rc == 3, (
            f"expected exit 3 (DB unavailable) but got {rc}; "
            "window-scan failures must not silently succeed"
        )

    def test_main_continues_after_refused_session(self, monkeypatch, tmp_path):
        from apps.cli.db import rollback as rollback_cli

        # ``main`` reaches ``_emit_metrics`` → ``append_jsonl_record``, which
        # appends a ``rollback_summary`` line to ``$REPORTS_DIR/D1/d1_drift.jsonl``
        # (resolved at call time, defaulting to the real ``reports/`` dir). Point
        # REPORTS_DIR at a tmp path so this test never dirties the git-tracked
        # production drift log.
        monkeypatch.setenv("REPORTS_DIR", str(tmp_path))

        calls = []
        closed = []

        monkeypatch.setattr(rollback_cli, "init_db", lambda: None)
        monkeypatch.setattr(rollback_cli, "close_db", lambda: closed.append(True))
        monkeypatch.setattr(
            rollback_core,
            "_resolve_target_sessions",
            lambda _args, _normalized: [1, 2],
        )
        monkeypatch.setattr(
            rollback_core,
            "_detect_cross_day",
            lambda *args, **kwargs: False,
        )

        def fake_rollback(sid, **_kwargs):
            calls.append(sid)
            if sid == 1:
                raise ValueError("committed")
            return {"history": {"drift_skipped": 0}}

        monkeypatch.setattr(rollback_core, "db_rollback_session", fake_rollback)

        assert rollback_cli.main(["--apply"]) == 2
        assert calls == [1, 2]
        assert len(closed) == 1


# ── Reports-scope rollback ───────────────────────────────────────────────


class TestRollbackReports:
    def test_deletes_session_rows_but_keeps_committed(self):
        # A doomed in-progress session…
        sid_failed = _create_session()
        # …and a successful one we must NOT touch.
        sid_good = _create_session()
        db_mark_session_committed(sid_good)

        with get_db() as conn:
            for sid in (sid_failed, sid_good):
                conn.execute(
                    "INSERT INTO ReportMovies (SessionId, Href, VideoCode) "
                    "VALUES (?, ?, ?)",
                    (sid, f"/v/{sid}", f"CODE-{sid}"),
                )

        result = db_rollback_session(sid_failed, scope="reports")
        assert result["reports"]["ReportMovies"] == 1
        assert result["reports"]["ReportSessions"] == 1

        # Forced rollback coverage lives in
        # TestRollbackRefusesCommitted::test_refuses_without_force.

        with get_db() as conn:
            ids = [r["Id"] for r in conn.execute(
                "SELECT Id FROM ReportSessions ORDER BY Id"
            ).fetchall()]
        assert sid_good in ids
        assert sid_failed not in ids

    def test_dry_run_reports_counts_without_mutation(self):
        sid = _create_session()
        with get_db() as conn:
            conn.execute(
                "INSERT INTO ReportMovies (SessionId, Href, VideoCode) "
                "VALUES (?, ?, ?)",
                (sid, "/v/X", "X-1"),
            )

        result = db_rollback_session(sid, scope="reports", dry_run=True)
        assert result["reports"]["ReportMovies"] == 1
        assert result["reports"]["ReportSessions"] == 1

        with get_db() as conn:
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM ReportMovies WHERE SessionId=?",
                (sid,),
            ).fetchone()["n"]
        assert n == 1


# ── Refusal of committed sessions ────────────────────────────────────────


class TestRollbackRefusesCommitted:
    def test_refuses_without_force(self):
        sid = _create_session()
        db_mark_session_committed(sid)
        with pytest.raises(ValueError, match="committed"):
            db_rollback_session(sid)

    def test_force_overrides(self):
        sid = _create_session()
        with get_db() as conn:
            conn.execute(
                "INSERT INTO ReportMovies (SessionId, Href, VideoCode) "
                "VALUES (?, ?, ?)",
                (sid, "/v/force", "FORCE-001"),
            )
        db_mark_session_committed(sid)
        result = db_rollback_session(sid, force=True, scope="reports")
        # Even with force, _rollback_reports keeps committed ReportSessions
        # row intact (only it would have been deleted by removing the WHERE
        # clause). The other tables still get cleaned.
        assert "reports" in result
        with get_db() as conn:
            remaining = conn.execute(
                "SELECT COUNT(*) AS n FROM ReportMovies WHERE SessionId=?",
                (sid,),
            ).fetchone()["n"]
            session = conn.execute(
                "SELECT Status FROM ReportSessions WHERE Id=?", (sid,),
            ).fetchone()
        assert remaining == 0
        assert session is not None
        assert session["Status"] == "committed"

    def test_unknown_scope_raises(self):
        sid = _create_session()
        with pytest.raises(ValueError, match="scope"):
            db_rollback_session(sid, scope="garbage")


# ── Operations-scope rollback ────────────────────────────────────────────


class TestRollbackOperations:
    def test_dedup_align_deleted_by_session_pikpak_kept(self):
        sid_a = _create_session()
        sid_b = _create_session()

        db_append_pikpak_history(
            {"torrent_hash": "h1", "torrent_name": "n1"},
            session_id=sid_a,
        )
        db_append_pikpak_history(
            {"torrent_hash": "h2", "torrent_name": "n2"},
            session_id=sid_b,
        )

        db_append_dedup_record(
            {"video_code": "ABC-001", "existing_gdrive_path": "/a/1"},
            session_id=sid_a,
        )
        db_append_dedup_record(
            {"video_code": "ABC-002", "existing_gdrive_path": "/a/2"},
            session_id=sid_b,
        )

        db_upsert_align_no_exact_match("XYZ-001", session_id=sid_a)
        db_upsert_align_no_exact_match("XYZ-002", session_id=sid_b)

        result = db_rollback_session(sid_a, scope="operations")
        # PikpakHistory records qB deletes / PikPak tasks really done: kept.
        assert "PikpakHistory" not in result["operations"]
        assert result["operations"]["DedupRecords"] == 1
        assert result["operations"]["InventoryAlignNoExactMatch"] == 1

        with get_db() as conn:
            assert conn.execute(
                "SELECT COUNT(*) AS n FROM PikpakHistory WHERE SessionId=?",
                (sid_a,),
            ).fetchone()["n"] == 1
            assert conn.execute(
                "SELECT COUNT(*) AS n FROM PikpakHistory WHERE SessionId=?",
                (sid_b,),
            ).fetchone()["n"] == 1

    def test_dedup_deletes_session_rows_even_when_marked_deleted(self):
        """Rows created by the failed session are deleted even after soft-delete."""
        sid = _create_session()
        db_append_dedup_record(
            {"video_code": "ABC-001", "existing_gdrive_path": "/a/1"},
            session_id=sid,
        )
        db_mark_records_deleted(
            [("/a/1", "2026-05-04 10:00:00")],
            session_id=sid,
        )

        result = db_rollback_session(sid, scope="operations")
        assert result["operations"]["DedupRecords"] == 1

        with get_db() as conn:
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM DedupRecords WHERE SessionId=?",
                (sid,),
            ).fetchone()["n"]
        assert n == 0

    def test_dedup_restores_preexisting_rows_marked_deleted_by_session(self):
        sid = _create_session()
        row_id = db_append_dedup_record(
            {"video_code": "ABC-003", "existing_gdrive_path": "/a/3"},
            session_id=None,
        )
        db_mark_records_deleted(
            [("/a/3", "2026-05-04 10:00:00")],
            session_id=sid,
        )

        result = db_rollback_session(sid, scope="operations")
        assert result["operations"]["DedupRecords.restored"] == 1
        assert result["operations"]["DedupRecords"] == 0

        with get_db() as conn:
            row = conn.execute(
                "SELECT IsDeleted, DateTimeDeleted, SessionId "
                "FROM DedupRecords WHERE Id=?",
                (row_id,),
            ).fetchone()
            backup = conn.execute(
                "SELECT name FROM sqlite_master WHERE name=?",
                (f"DedupRecordsRollback_{sid}",),
            ).fetchone()
        assert row["IsDeleted"] == 0
        assert row["DateTimeDeleted"] is None
        assert row["SessionId"] is None
        assert backup is None

    def test_explicit_none_session_id_writes_untagged_rows(self):
        # ADR-046 P5: an explicit ``session_id=None`` writes an untagged row
        # (SessionId NULL) and must never raise — nullable Operations tables.
        dedup_id = db_append_dedup_record(
            {"video_code": "ABC-004", "existing_gdrive_path": "/a/4"},
            session_id=None,
        )
        db_upsert_align_no_exact_match(
            "XYZ-004",
            session_id=None,
        )

        with get_db() as conn:
            dedup = conn.execute(
                "SELECT SessionId FROM DedupRecords WHERE Id=?",
                (dedup_id,),
            ).fetchone()
            align = conn.execute(
                "SELECT SessionId FROM InventoryAlignNoExactMatch WHERE VideoCode=?",
                ("XYZ-004",),
            ).fetchone()
        assert dedup["SessionId"] is None
        assert align["SessionId"] is None


# ── Rclone staging-then-swap ─────────────────────────────────────────────


class TestRcloneStagingSwap:
    @staticmethod
    def _entry(video_code: str, folder_path: str) -> dict:
        return {
            "VideoCode": video_code,
            "SensorCategory": "censored",
            "SubtitleCategory": "subtitle",
            "FolderPath": folder_path,
            "FolderSize": 1024,
            "FileCount": 1,
            "DateTimeScanned": "2026-05-04 19:30:00",
        }

    def test_open_append_swap_replaces_main(self):
        sid = _create_session()
        # Seed main table with a row from a previous run so we can verify
        # the swap actually replaces it.
        db_replace_rclone_inventory(
            [self._entry("OLD-001", "/old/a")],
            session_id=None,
        )
        with get_db() as conn:
            assert conn.execute(
                "SELECT COUNT(*) AS n FROM RcloneInventory"
            ).fetchone()["n"] == 1

        staging = db_open_rclone_staging(session_id=sid)
        assert staging is not None
        # The staging name suffix sanitizes `.` / `-` from the TEXT
        # snowflake to `_` so it stays a valid SQL identifier.
        assert staging.endswith(_session_id_to_identifier_suffix(sid))

        db_append_rclone_staging(
            [
                self._entry("NEW-001", "/new/a"),
                self._entry("NEW-002", "/new/b"),
            ],
            session_id=sid,
        )

        n = db_swap_rclone_inventory(session_id=sid)
        assert n == 2

        with get_db() as conn:
            codes = sorted(
                r["VideoCode"] for r in conn.execute(
                    "SELECT VideoCode FROM RcloneInventory ORDER BY VideoCode"
                ).fetchall()
            )
            # Staging table must be dropped post-swap
            staging_exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE name=?", (staging,),
            ).fetchone()
        assert codes == ["NEW-001", "NEW-002"]
        assert staging_exists is None

    def test_merge_staging_refreshes_only_selected_years(self):
        sid = _create_session()
        db_replace_rclone_inventory(
            [
                self._entry("KEEP-001", "2025/actor/KEEP-001"),
                self._entry("OLD-001", "2026/actor/OLD-001"),
            ],
            session_id=None,
        )

        staging = db_open_rclone_staging(session_id=sid)
        db_append_rclone_staging(
            [
                self._entry("NEW-001", "2026/actor/NEW-001"),
                self._entry("SKIP-001", "2025/actor/SKIP-001"),
            ],
            session_id=sid,
        )

        n = db_merge_rclone_inventory_from_stage(
            session_id=sid,
            years=["2026"],
        )

        with get_db() as conn:
            rows = conn.execute(
                "SELECT VideoCode FROM RcloneInventory ORDER BY VideoCode"
            ).fetchall()
            staging_exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE name=?", (staging,),
            ).fetchone()
        assert n == 2
        assert [row["VideoCode"] for row in rows] == ["KEEP-001", "NEW-001"]
        assert staging_exists is None

    def test_drop_staging_leaves_main_untouched(self):
        sid = _create_session()
        db_replace_rclone_inventory(
            [self._entry("KEEP-001", "/old/a")],
            session_id=None,
        )

        staging = db_open_rclone_staging(session_id=sid)
        db_append_rclone_staging(
            [self._entry("LOST-001", "/lost/a")],
            session_id=sid,
        )
        db_drop_rclone_staging(sid)

        with get_db() as conn:
            codes = [r["VideoCode"] for r in conn.execute(
                "SELECT VideoCode FROM RcloneInventory"
            ).fetchall()]
            staging_exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE name=?", (staging,),
            ).fetchone()
        assert codes == ["KEEP-001"]
        assert staging_exists is None

    def test_rollback_drops_orphan_staging(self):
        sid = _create_session()
        db_open_rclone_staging(session_id=sid)
        # Mid-run crash before swap → rollback should DROP the staging.
        result = db_rollback_session(sid, scope="operations")
        staging_name = (
            f"RcloneInventoryStaging_"
            f"{_session_id_to_identifier_suffix(sid)}"
        )
        assert result["operations"][staging_name] == 1
        with get_db() as conn:
            assert conn.execute(
                "SELECT name FROM sqlite_master WHERE name=?", (staging_name,),
            ).fetchone() is None


# ── Application-generated session id (Phase 2) ───────────────────────────


class TestApplicationGeneratedSessionId:
    def test_db_create_report_session_returns_application_id(self):
        sid = db_create_report_session(
            report_type="DailyReport",
            report_date="2026-05-08",
            csv_filename="phase2.csv",
        )
        # The id must match the canonical TEXT snowflake shape (post
        # 2026-05-13). AUTOINCREMENT would have produced None / "1" / etc.
        assert isinstance(sid, str) and _SESSION_ID_PATTERN.match(sid), (
            f"Application-generated id should match the ISO-like snowflake "
            f"shape, got {sid!r}."
        )

        with get_db() as conn:
            row = conn.execute(
                "SELECT Id FROM ReportSessions WHERE CsvFilename=?",
                ("phase2.csv",),
            ).fetchone()
        assert row is not None
        assert row["Id"] == sid

    def test_consecutive_session_ids_are_strictly_increasing(self):
        a = db_create_report_session(
            report_type="DailyReport",
            report_date="2026-05-08",
            csv_filename="phase2-a.csv",
        )
        b = db_create_report_session(
            report_type="DailyReport",
            report_date="2026-05-08",
            csv_filename="phase2-b.csv",
        )
        assert b > a

    def test_run_identity_columns_are_persisted(self):
        sid = db_create_report_session(
            report_type="DailyReport",
            report_date="2026-05-08",
            csv_filename="phase2-runid.csv",
            run_id="123456789",
            run_attempt=2,
        )
        with get_db() as conn:
            row = conn.execute(
                "SELECT RunId, RunAttempt FROM ReportSessions WHERE Id=?",
                (sid,),
            ).fetchone()
        assert row["RunId"] == "123456789"
        assert row["RunAttempt"] == 2

    def test_db_count_in_progress_sessions_for_run(self):
        db_create_report_session(
            report_type="DailyReport",
            report_date="2026-05-08",
            csv_filename="phase2-count-1.csv",
            run_id="rid-A",
            run_attempt=1,
        )
        db_create_report_session(
            report_type="DailyReport",
            report_date="2026-05-08",
            csv_filename="phase2-count-2.csv",
            run_id="rid-A",
            run_attempt=1,
        )
        db_create_report_session(
            report_type="DailyReport",
            report_date="2026-05-08",
            csv_filename="phase2-count-3.csv",
            run_id="rid-B",
            run_attempt=1,
        )

        assert db_count_in_progress_sessions_for_run("rid-A", 1) == 2
        assert db_count_in_progress_sessions_for_run("rid-A", 2) == 0
        assert db_count_in_progress_sessions_for_run("rid-B", 1) == 1

    def test_db_find_sessions_by_run(self):
        sid = db_create_report_session(
            report_type="DailyReport",
            report_date="2026-05-08",
            csv_filename="phase2-by-run.csv",
            run_id="rid-find",
            run_attempt=3,
        )
        ids = db_find_sessions_by_run("rid-find", 3)
        assert ids == [sid]


# ── FailureReason persistence ────────────────────────────────────────────


class TestFailureReason:
    def test_rollback_persists_failure_reason(self):
        sid = _create_session()
        db_rollback_session(
            sid, scope="reports", failure_reason="workflow_cancel",
        )
        # ReportSessions row was deleted (reports scope), so a fresh
        # mark_failed call exercises the same column path on a new row.
        sid2 = _create_session()
        db_mark_session_failed(sid2, reason="runtime_error")
        with get_db() as conn:
            row = conn.execute(
                "SELECT FailureReason FROM ReportSessions WHERE Id=?",
                (sid2,),
            ).fetchone()
        assert row["FailureReason"] == "runtime_error"


# ── Scope filtering ──────────────────────────────────────────────────────


class TestRollbackScopeFiltering:
    def test_reports_scope_only_touches_reports(self):
        sid = _create_session()
        db_append_pikpak_history(
            {"torrent_hash": "h1", "torrent_name": "n1"},
            session_id=sid,
        )

        result = db_rollback_session(sid, scope="reports")
        assert "reports" in result
        assert "operations" not in result
        assert "history" not in result

        # PikpakHistory row must survive a reports-only rollback.
        with get_db() as conn:
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM PikpakHistory WHERE SessionId=?",
                (sid,),
            ).fetchone()["n"]
        assert n == 1

    def test_operations_scope_only_touches_operations(self):
        sid = _create_session()
        db_append_pikpak_history(
            {"torrent_hash": "h1", "torrent_name": "n1"},
            session_id=sid,
        )

        result = db_rollback_session(sid, scope="operations")
        assert "operations" in result
        assert "reports" not in result

        # ReportSessions row must survive an operations-only rollback.
        with get_db() as conn:
            row = conn.execute(
                "SELECT Status FROM ReportSessions WHERE Id=?", (sid,),
            ).fetchone()
        # _rollback_session marks the session 'failed' as a side-effect
        # for traceability — that's expected.
        assert row is not None
        assert row["Status"] == "failed"


# ── Newer session-tagged tables: provenance is PRESERVED ─────────────────


class TestRollbackPreservesProvenanceTables:
    """Regression: a rolled-back session must PRESERVE the newer session-tagged
    enrichment / audit / projection tables. Their session_id is provenance, not
    an ownership FK, and the ADRs decouple them from session/rollback:

      * PipelineEvent / RunEventSummary — ADR-036 append-only event spine (it
        records the SessionFailed event) and its projection.
      * ParseRunFieldFill — ADR-035 enrichment, off the Pending->Commit path.
      * OpsIncidents — ADR-035/026 diagnosis of the very run being rolled back.
      * AcquisitionOutcome — ADR-033 D10 (bypasses session/rollback); keyed by
        qb_hash, so the torrent really sits in qB and the reconcile loop must
        keep tracking it.
      * EmailNotificationHistory — records emails actually sent.

    Cascading a rollback into any of these would drop the failed run's own
    record or orphan a live external resource from its tracker.
    """

    @staticmethod
    def _seed_reports(conn, sid):
        conn.execute(
            "INSERT INTO RunEventSummary (session_id, event_type, count) "
            "VALUES (?, ?, ?)",
            (sid, "RunStarted", 1),
        )
        conn.execute(
            "INSERT INTO ParseRunFieldFill "
            "(session_id, page_type, field, fill_rate, sample_count) "
            "VALUES (?, ?, ?, ?, ?)",
            (sid, "index", "href", 1.0, 100),
        )
        conn.execute(
            "INSERT INTO OpsIncidents (incident_id, trigger_source, "
            "incident_type, model_version, detector_version, "
            "bundle_schema_version, session_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"inc-{sid}", "sentinel", "parse_drift", "m", "d", "b", sid),
        )
        conn.execute(
            "INSERT INTO PipelineEvent (session_id, event_type, entity_type, "
            "created_at) VALUES (?, ?, ?, ?)",
            (sid, "SessionFailed", "session", "2026-05-31T00:00:00Z"),
        )

    def test_reports_scope_preserves_enrichment_tables(self):
        sid = _create_session()
        with get_db() as conn:
            self._seed_reports(conn, sid)
            # A genuinely session-owned FK child that SHOULD be cleared, to
            # prove the rollback still ran against this session.
            conn.execute(
                "INSERT INTO ReportMovies (SessionId, Href, VideoCode) "
                "VALUES (?, ?, ?)",
                (sid, "/v/x", "X-1"),
            )

        db_rollback_session(sid, scope="reports")

        with get_db() as conn:
            # FK child cleared (sanity: the rollback acted on this session).
            assert conn.execute(
                "SELECT COUNT(*) AS n FROM ReportMovies WHERE SessionId=?",
                (sid,),
            ).fetchone()["n"] == 0
            # Provenance/enrichment tables PRESERVED.
            for table in (
                "RunEventSummary", "ParseRunFieldFill", "OpsIncidents",
                "PipelineEvent",
            ):
                kept = conn.execute(
                    f"SELECT COUNT(*) AS n FROM {table} WHERE session_id=?",
                    (sid,),
                ).fetchone()["n"]
                assert kept == 1, f"{table} must survive rollback"

    def test_operations_scope_preserves_acquisition_and_email(self):
        sid = _create_session()
        with get_db() as conn:
            conn.execute(
                "INSERT INTO AcquisitionOutcome (qb_hash, session_id, state) "
                "VALUES (?, ?, ?)",
                (f"hash-{sid}", sid, "queued"),
            )
            conn.execute(
                "INSERT INTO EmailNotificationHistory "
                "(SessionId, Recipient, Subject, SentAt) VALUES (?, ?, ?, ?)",
                (sid, "a@b.c", "subj", "2026-05-31T00:00:00Z"),
            )
            # A genuinely session-owned ops row that SHOULD be cleared.
            db_append_dedup_record(
                {"video_code": "ABC-001", "existing_gdrive_path": "/a/1"},
                session_id=sid,
            )
            # Records an external action (qB delete / PikPak task): kept.
            db_append_pikpak_history(
                {"torrent_hash": "h1", "torrent_name": "n1"}, session_id=sid,
            )

        result = db_rollback_session(sid, scope="operations")
        # Preserved tables are not reported among the deletes.
        assert "AcquisitionOutcome" not in result["operations"]
        assert "PikpakHistory" not in result["operations"]
        assert result["operations"]["DedupRecords"] == 1

        with get_db() as conn:
            assert conn.execute(
                "SELECT COUNT(*) AS n FROM PikpakHistory WHERE SessionId=?",
                (sid,),
            ).fetchone()["n"] == 1
            assert conn.execute(
                "SELECT COUNT(*) AS n FROM AcquisitionOutcome WHERE session_id=?",
                (sid,),
            ).fetchone()["n"] == 1
            assert conn.execute(
                "SELECT COUNT(*) AS n FROM EmailNotificationHistory WHERE SessionId=?",
                (sid,),
            ).fetchone()["n"] == 1
