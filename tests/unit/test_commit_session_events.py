"""Pin the ADR-036 commit-class emit placement in apps.cli.db.commit_session.

The event must agree with reality about what committed (ADR-036 D4):

* ``SessionCommitted`` fires only AFTER ``transition(sid, "committed")``
  succeeds — never merely because the pending drain succeeded. A drain that
  succeeds but whose status transition then fails must NOT emit
  ``SessionCommitted``.
* ``SessionFailed`` fires on BOTH failure paths: a drain exception and a
  transition exception.

These tests mock the heavy collaborators and assert the emitted event types
per control-flow path, so a future refactor that moves the emit call back to
the drain-success log (the original IMP placement) would regress and fail.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import apps.cli.db.commit_session as cs
from javdb.ops.sentinel.models import DriftFinding, SentinelVerdict
from javdb.storage.sessions.pending_verify import F_STATS_READ_ERROR


def _emitted_types(recorder):
    """Event types passed to the patched _emit_event recorder."""
    return [c.args[0] for c in recorder.call_args_list]


@pytest.fixture
def harness(monkeypatch):
    """Patch commit_session collaborators; return a configurable namespace.

    Caller sets ``h.transition_raises`` / ``h.drain_raises`` before invoking
    ``cs.main([...])``; ``h.emit`` records every _emit_event call.
    """
    from unittest.mock import MagicMock

    state = SimpleNamespace(
        transition_raises=False,
        drain_raises=False,
        pending_stats_raises=False,
    )

    monkeypatch.setattr(cs, "init_db", lambda *a, **k: None)
    monkeypatch.setattr(cs, "close_db", lambda *a, **k: None)
    state.records = []
    monkeypatch.setattr(
        cs,
        "append_jsonl_record",
        lambda record: state.records.append(record),
    )
    monkeypatch.setattr(cs, "attach_run_identity", lambda *a, **k: None)
    monkeypatch.setattr(cs, "write_github_output", lambda *a, **k: None)
    monkeypatch.setattr(
        cs, "read_session_pre_state",
        lambda sid: SimpleNamespace(
            write_mode="pending", status="in_progress", read_failed=False,
        ),
    )

    class _Repo:
        def pending_session_stats(self, sid):
            if state.pending_stats_raises:
                raise RuntimeError("stats boom")
            return {"pending_residual_count": 0}

        def commit_session(self, sid):
            if state.drain_raises:
                raise RuntimeError("drain boom")
            return {"residual_cleanup": False, "pending_deleted": 0}

    monkeypatch.setattr(cs, "HistoryRepo", lambda *a, **k: _Repo())

    def _transition(sid, status, **_kwargs):
        if state.transition_raises:
            raise RuntimeError("transition boom")
        return 1

    monkeypatch.setattr(cs, "transition", _transition)

    emit = MagicMock()
    monkeypatch.setattr(cs, "_emit_event", emit)
    state.emit = emit
    return state


def test_successful_commit_emits_session_committed_only(harness):
    rc = cs.main(["--session-id", "S1", "--no-claim-commit"])
    assert rc == 0
    assert _emitted_types(harness.emit) == ["SessionCommitted"]


def test_transition_failure_emits_session_failed_not_committed(harness):
    # Drain succeeds but the status transition fails: the log must NOT claim
    # the session committed. This is the corrected-placement guarantee.
    harness.transition_raises = True
    rc = cs.main(["--session-id", "S1", "--no-claim-commit"])
    assert rc == 1
    assert _emitted_types(harness.emit) == ["SessionFailed"]


def test_drain_failure_emits_session_failed(harness):
    harness.drain_raises = True
    rc = cs.main(["--session-id", "S1", "--no-claim-commit"])
    assert rc == 1
    assert _emitted_types(harness.emit) == ["SessionFailed"]


def test_pending_stats_failure_does_not_block_verify_record(harness):
    harness.pending_stats_raises = True
    rc = cs.main(["--session-id", "S1", "--no-claim-commit"])
    assert rc == 0
    assert _emitted_types(harness.emit) == ["SessionCommitted"]
    assert harness.records[-1][F_STATS_READ_ERROR] is True


# ── ADR-035 site-contract gate — drives the REAL commit path (cs.main) ───────
# (Unlike tests/unit/test_commit_gate_site_drift.py, which only asserts the
# sentinel *verdict*, these exercise commit_session's gating control flow.)


def test_site_drift_gate_blocks_commit_on_critical(harness, monkeypatch):
    """Critical drift routes the session to the failure path and must NEVER
    reach the pending-rows drain (ADR-035 D3)."""
    monkeypatch.setattr(
        cs, "_sentinel_evaluate",
        lambda sid: SentinelVerdict(
            critical=True,
            findings=[DriftFinding("index", "href", "critical", 0.05, 0.99)],
            evaluated=1,
        ),
    )

    drained: list = []

    class _NoDrainRepo:
        def pending_session_stats(self, sid):
            return {"pending_residual_count": 0}

        def commit_session(self, sid):
            drained.append(sid)  # the gate must prevent this from running
            return {"residual_cleanup": False, "pending_deleted": 0}

    monkeypatch.setattr(cs, "HistoryRepo", lambda *a, **k: _NoDrainRepo())

    rc = cs.main(["--session-id", "S1", "--no-claim-commit"])

    assert rc == 1
    assert _emitted_types(harness.emit) == ["SessionFailed"]
    assert drained == []  # critical drift gated the drain out entirely


def test_site_drift_gate_allows_clean_run(harness, monkeypatch):
    """A clean verdict commits normally and marks the run baseline-eligible."""
    marked: list = []
    monkeypatch.setattr(cs, "_sentinel_evaluate", lambda sid: SentinelVerdict(critical=False))
    monkeypatch.setattr(cs, "_sentinel_mark_committed", lambda sid: marked.append(sid))

    rc = cs.main(["--session-id", "S1", "--no-claim-commit"])

    assert rc == 0
    assert _emitted_types(harness.emit) == ["SessionCommitted"]
    assert marked == ["S1"]


def test_site_drift_gate_fails_open_on_sentinel_error(harness, monkeypatch):
    """A sentinel evaluation error must NOT block the commit (fail-open)."""
    def _boom(sid):
        raise RuntimeError("sentinel boom")

    monkeypatch.setattr(cs, "_sentinel_evaluate", _boom)
    monkeypatch.setattr(cs, "_sentinel_mark_committed", lambda sid: None)

    rc = cs.main(["--session-id", "S1", "--no-claim-commit"])

    assert rc == 0
    assert _emitted_types(harness.emit) == ["SessionCommitted"]


@pytest.mark.parametrize("hook", ["retry_failed_unstages", "retry_failed_queued"])
def test_failed_handoff_retry_blocks_drain(harness, monkeypatch, hook):
    """BFR-052: a failed retry of an uploader hand-off (a rejected magnet it
    could not unstage, #12, or an AcquisitionOutcome 'queued' row it could not
    write) must never let the session drain; the commit step fails instead."""
    def _boom(sid):
        raise RuntimeError("D1 down")

    monkeypatch.setattr(cs, hook, _boom)
    drained: list = []

    class _Repo:
        def pending_session_stats(self, sid):
            return {"pending_residual_count": 0}

        def commit_session(self, sid):
            drained.append(sid)
            return {"residual_cleanup": False, "pending_deleted": 0}

    monkeypatch.setattr(cs, "HistoryRepo", lambda *a, **k: _Repo())
    rc = cs.main(["--session-id", "S1", "--no-claim-commit"])
    assert rc == 1
    assert drained == []
    assert _emitted_types(harness.emit) == ["SessionFailed"]
