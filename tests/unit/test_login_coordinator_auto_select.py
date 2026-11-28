"""ADR-063: LoginCoordinator picks the login proxy itself when LOGIN_PROXY_NAME is empty."""

from __future__ import annotations

import queue
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from javdb.proxy.coordinator.login_state_client import (
    AcquireLeaseResult,
    LoginStateGetResult,
    LoginStateUnavailable,
    PublishResult,
    RecordAttemptResult,
    ReleaseLeaseResult,
)
from javdb.spider.fetch import login_coordinator as lc_mod
from javdb.spider.fetch.login_coordinator import (
    LOGIN_PROXY_CANDIDATE_LIMIT,
    LoginCoordinator,
)
from javdb.spider.runtime.context import LoginRunState
from javdb.spider.runtime.login_ledger import PROCESS_LOGIN_LEDGER

NOW = 1_800_000_000_000


def _worker(worker_id: int, name: str, alive: bool = True):
    return SimpleNamespace(
        worker_id=worker_id,
        proxy_name=name,
        proxy_config={"http": f"http://{name}:1"},
        _handler=SimpleNamespace(config=SimpleNamespace(javdb_session_cookie="")),
        is_alive=lambda: alive,
    )


def _directory(last_success=None, blocked=None, version=0, cookie=None):
    return LoginStateGetResult(
        proxy_name=None, cookie=cookie, version=version, last_verified_at=0,
        has_active_lease=False, server_time_ms=NOW,
        last_success_proxy=last_success, login_blocked=blocked or {},
    )


def _runtime(client, signal=None):
    return SimpleNamespace(
        login=LoginRunState(),
        services=SimpleNamespace(
            login_state_client=client, request_handler=None, proxy_selection_signal=signal,
        ),
        runner_registry=SimpleNamespace(holder_id="runner-test"),
    )


def _coordinator(names, client, *, pin=None, signal=None):
    workers = [_worker(i, n) for i, n in enumerate(names)]
    return LoginCoordinator(
        all_workers=workers, login_proxy_name=pin, runtime=_runtime(client, signal),
    ), workers


def _client(directory):
    client = MagicMock()
    client.get_state.return_value = directory
    return client


def _order(coord, exclude=()):
    return [w.proxy_name for w in coord._candidate_order(set(exclude))]


class TestCandidateOrder:
    def test_last_success_proxy_goes_first(self):
        coord, _ = _coordinator(["A", "B", "C"], _client(_directory(last_success="C")))
        assert _order(coord) == ["C", "A", "B"]

    def test_blocked_proxy_is_skipped(self):
        coord, _ = _coordinator(["A", "B", "C"], _client(_directory(blocked={"B": NOW + 1_000})))
        assert _order(coord) == ["A", "C"]

    def test_expired_block_is_not_applied(self):
        coord, _ = _coordinator(["A", "B"], _client(_directory(blocked={"A": NOW - 1})))
        assert _order(coord) == ["A", "B"]

    def test_rest_sorted_by_health_score_when_signal_configured(self):
        scores = {"A": 0.2, "B": 0.9, "C": None}
        signal = SimpleNamespace(score_for=lambda name: scores[name])
        coord, _ = _coordinator(["A", "B", "C"], _client(_directory()), signal=signal)
        assert _order(coord) == ["B", "A", "C"]

    def test_rest_keeps_pool_order_without_signal(self):
        coord, _ = _coordinator(["A", "B", "C"], _client(_directory()))
        assert _order(coord) == ["A", "B", "C"]

    def test_exited_worker_stays_excluded(self):
        coord, workers = _coordinator(["A", "B"], _client(_directory(last_success="A")))
        workers[0]._started = SimpleNamespace(is_set=lambda: True)
        workers[0].is_alive = lambda: False
        assert _order(coord) == ["B"]

    def test_exclude_set_is_honoured(self):
        coord, _ = _coordinator(["A", "B"], _client(_directory(last_success="A")))
        assert _order(coord, exclude={"A"}) == ["B"]


class TestProcessLimit:
    def test_a_fourth_distinct_proxy_is_refused(self):
        coord, workers = _coordinator(["A", "B", "C", "D"], _client(_directory()))
        PROCESS_LOGIN_LEDGER.candidates_tried.update({"A", "B", "C"})
        assert LOGIN_PROXY_CANDIDATE_LIMIT == 3
        assert _order(coord) == ["A", "B", "C"]
        assert coord._may_log_in(workers[3]) is False

    def test_an_already_tried_proxy_is_still_allowed(self):
        coord, workers = _coordinator(["A", "B", "C", "D"], _client(_directory()))
        PROCESS_LOGIN_LEDGER.candidates_tried.update({"A", "B", "C"})
        assert coord._may_log_in(workers[0]) is True


class TestPinMode:
    def test_pin_ignores_blocks_and_the_process_limit(self):
        client = _client(_directory(last_success="B", blocked={"A": NOW + 1_000}))
        coord, workers = _coordinator(["A", "B"], client, pin="A")
        PROCESS_LOGIN_LEDGER.candidates_tried.update({"X", "Y", "Z"})
        assert _order(coord) == ["A"]
        assert coord._may_log_in(workers[0]) is True
        assert coord._may_log_in(workers[1]) is False


class TestFailOpen:
    @pytest.mark.parametrize("client", [None, "raises"])
    def test_no_directory_means_pool_order_and_no_blocks(self, client):
        if client == "raises":
            client = MagicMock()
            client.get_state.side_effect = LoginStateUnavailable("down")
        coord, _ = _coordinator(["A", "B"], client)
        assert _order(coord) == ["A", "B"]

    def test_the_process_limit_still_applies_when_the_directory_is_down(self):
        client = MagicMock()
        client.get_state.side_effect = LoginStateUnavailable("down")
        coord, _ = _coordinator(["A", "B", "C", "D"], client)
        PROCESS_LOGIN_LEDGER.candidates_tried.update({"A", "B", "C"})
        assert _order(coord) == ["A", "B", "C"]


# ── Task 5: one lease per candidate, record-before-release, adopt ───────────


class RecordingClient:
    """Fake LoginStateClient that records the order of calls."""

    def __init__(self, directory, *, newer_after_lease=None):
        self.calls: list[tuple] = []
        self.directory = directory
        self.newer_after_lease = newer_after_lease  # directory returned after the first lease
        self._leases = 0

    def get_state(self):
        self.calls.append(("get_state",))
        if self.newer_after_lease is not None and self._leases >= 1:
            return self.newer_after_lease
        return self.directory

    def acquire_lease(self, holder, target, ttl_ms):
        self._leases += 1
        self.calls.append(("acquire", target, ttl_ms))
        return AcquireLeaseResult(
            acquired=True, holder_id=holder, target_proxy_name=target,
            lease_expires_at=NOW + ttl_ms, server_time_ms=NOW,
        )

    def record_attempt(self, holder, proxy, outcome, reason=None):
        self.calls.append(("record", proxy, outcome, reason))
        return RecordAttemptResult(1, 1 if outcome == "failure" else 0, 0, NOW)

    def release_lease(self, holder):
        self.calls.append(("release",))
        return ReleaseLeaseResult(released=True, server_time_ms=NOW)

    def publish(self, holder_id, proxy_name, cookie):
        self.calls.append(("publish", proxy_name))
        return PublishResult(ok=True, version=9, server_time_ms=NOW)

    def kinds(self):
        return [c[0] for c in self.calls]


def _fake_login(coord, results):
    """Patch ``_login_and_verify`` to play *results* ((verified, reason) per call)."""
    seen = []
    queue_of = list(results)

    def fake(worker, *, defer_publish=False, deadline=None):
        seen.append((worker.proxy_name, deadline))
        PROCESS_LOGIN_LEDGER.candidates_tried.add(worker.proxy_name)  # as the real login does
        verified, reason = queue_of.pop(0)
        ctx = coord._login_state()
        ctx.last_login_failure_reason = None if verified else reason
        ctx.login_attempts_per_proxy[worker.proxy_name] = (
            ctx.login_attempts_per_proxy.get(worker.proxy_name, 0) + 1
        )
        if verified:
            client = coord._login_state_client()
            if client is not None and not defer_publish:
                client.publish(holder_id="runner-test", proxy_name=worker.proxy_name, cookie="ck")
            return True, "ck"
        return False, None

    coord._login_and_verify = fake
    return seen


def _sweep(coord, exclude=()):
    task = SimpleNamespace(entry_index="1/10", failed_proxies=set(), login_exhausted=False)
    q = queue.Queue()
    return coord._find_and_login_next_worker_with_lease(
        set(exclude), task, q, "A",
    ), task, q


class TestPerCandidateLease:
    def test_one_lease_per_candidate_with_300s_ttl_and_a_240s_deadline(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B"], client)
        seen = _fake_login(coord, [(False, "cf_challenge"), (True, None)])
        before = time.monotonic()
        (wid, parked), _, _ = _sweep(coord)
        assert (wid, parked) == (1, False)
        assert [c for c in client.calls if c[0] == "acquire"] == [
            ("acquire", "A", 300_000), ("acquire", "B", 300_000),
        ]
        assert lc_mod._DO_LEASE_TTL_MS == 300_000
        for _, deadline in seen:
            assert before + 239 <= deadline <= time.monotonic() + 240

    def test_cf_challenge_records_the_reason_and_moves_on(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B"], client)
        seen = _fake_login(coord, [(False, "cf_challenge"), (True, None)])
        _sweep(coord)
        assert ("record", "A", "failure", "cf_challenge") in client.calls
        assert [p for p, _ in seen] == ["A", "B"]  # no second POST through A

    @pytest.mark.parametrize("reason", ["get_challenge", "transport"])
    def test_non_block_failures_move_on_without_a_block_reason(self, reason):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B"], client)
        seen = _fake_login(coord, [(False, reason), (True, None)])
        _sweep(coord)
        assert ("record", "A", "failure", None) in client.calls
        assert [p for p, _ in seen] == ["A", "B"]

    def test_captcha_failure_retries_the_same_proxy_within_limits(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B"], client)
        seen = _fake_login(coord, [(False, "captcha"), (True, None)])
        (wid, _), _, _ = _sweep(coord)
        assert [p for p, _ in seen] == ["A", "A"]
        assert wid == 0

    def test_same_proxy_retries_stop_at_the_per_proxy_limit(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B"], client)
        limit = lc_mod.LOGIN_ATTEMPTS_PER_PROXY_LIMIT
        seen = _fake_login(coord, [(False, "other")] * limit + [(True, None)])
        (wid, _), _, _ = _sweep(coord)
        assert [p for p, _ in seen] == ["A"] * limit + ["B"]
        assert wid == 1

    def test_record_attempt_is_sent_before_release_lease(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A"], client)
        _fake_login(coord, [(False, "cf_challenge")])
        _sweep(coord)
        kinds = client.kinds()
        assert kinds.index("record") < kinds.index("release")

    def test_no_combined_failure_for_an_untried_hint_proxy(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B"], client)
        _fake_login(coord, [(False, "cf_challenge")])
        _sweep(coord, exclude={"A"})
        records = [c for c in client.calls if c[0] == "record"]
        assert records == [("record", "B", "failure", "cf_challenge")]

    def test_a_sweep_with_no_eligible_proxy_takes_no_lease_and_records_nothing(self):
        client = RecordingClient(_directory(blocked={"A": NOW + 1_000}))
        coord, _ = _coordinator(["A"], client)
        (wid, parked), _, _ = _sweep(coord)
        assert (wid, parked) == (None, False)
        assert [c for c in client.calls if c[0] in ("acquire", "record")] == []


class TestAdoptBeforeLogin:
    def test_a_newer_cookie_after_the_lease_is_adopted_not_logged_in(self):
        newer = _directory(version=5, cookie="peer-cookie")
        newer = LoginStateGetResult(
            proxy_name="B", cookie="peer-cookie", version=5, last_verified_at=1,
            has_active_lease=False, server_time_ms=NOW,
            last_success_proxy="B", login_blocked={},
        )
        client = RecordingClient(_directory(), newer_after_lease=newer)
        coord, workers = _coordinator(["A", "B"], client)
        seen = _fake_login(coord, [])
        (wid, parked), task, q = _sweep(coord)
        assert parked is True and wid is None
        assert seen == []  # no signin POST
        assert workers[1]._handler.config.javdb_session_cookie == "peer-cookie"
        assert coord.logged_in_worker_id == workers[1].worker_id
        assert q.get_nowait() is task
        assert "release" in client.kinds()

    def test_a_candidate_blocked_after_the_lease_is_skipped(self):
        later = _directory(blocked={"A": NOW + 5_000})
        client = RecordingClient(_directory(), newer_after_lease=later)
        coord, _ = _coordinator(["A", "B"], client)
        seen = _fake_login(coord, [(True, None)])
        (wid, _), _, _ = _sweep(coord)
        assert [p for p, _ in seen] == ["B"]  # A was blocked by a peer after our lease
        assert wid == 1
        assert not any(c[0] == "record" and c[1] == "A" for c in client.calls)
        assert client.kinds().count("release") >= 2  # A's lease released, then B's


class TestPinModeLease:
    def test_pin_mode_still_reports_cf_challenge(self):
        client = RecordingClient(_directory())
        coord, workers = _coordinator(["A", "B"], client, pin="A")
        coord._login_and_verify = lambda w, **kw: (
            setattr(coord._login_state(), "last_login_failure_reason", "cf_challenge") or (False, None)
        )
        task = SimpleNamespace(entry_index="1/10", failed_proxies=set(), login_exhausted=False)
        verified, _, parked = coord._login_and_verify_with_lease(workers[0], task, queue.Queue())
        assert (verified, parked) == (False, False)
        assert ("record", "A", "failure", "cf_challenge") in client.calls
        assert client.kinds().index("record") < client.kinds().index("release")


class TestAutoSweepWithoutTheWorker:
    def test_auto_mode_logs_in_directly_when_no_client_is_configured(self):
        coord, workers = _coordinator(["A", "B"], None)
        seen = _fake_login(coord, [(True, None)])
        (wid, parked), _, _ = _sweep(coord)
        assert (wid, parked) == (0, False)
        assert [p for p, _ in seen] == ["A"]


# ── Task 6: all-blocked alert ───────────────────────────────────────────────

from javdb.proxy.coordinator.login_state_client import ReportAllBlockedResult  # noqa: E402


@pytest.fixture
def pool(monkeypatch):
    monkeypatch.setattr(lc_mod, "PROXY_POOL", [{"name": "A"}, {"name": "B"}])


def _blocked_client(first=True, blocked=None):
    client = RecordingClient(_directory(blocked=blocked or {"A": NOW + 3_600_000, "B": NOW + 7_200_000}))
    client.report_all_blocked = MagicMock(
        return_value=ReportAllBlockedResult(True, first, NOW + 3_600_000, NOW),
    )
    return client


def _handle(coord, workers):
    task = SimpleNamespace(
        entry_index="1/10", failed_proxies=set(), login_verified_after_refresh=False,
        meta={"video_code": "ABC-001"},
    )
    coord.handle_login_required(
        workers[0], task, "ABC-001", queue.Queue(), queue.Queue(),
    )
    return task


class TestAllBlockedAlert:
    def test_reports_once_and_emails_when_first(self, pool, monkeypatch):
        monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
        monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
        monkeypatch.setenv("GITHUB_RUN_ID", "42")
        sent = []
        monkeypatch.setattr(
            "javdb.integrations.notify.email.send_email",
            lambda subject, body, **kw: sent.append((subject, body)) or True,
        )
        client = _blocked_client()
        coord, workers = _coordinator(["A", "B"], client)
        task = _handle(coord, workers)
        client.report_all_blocked.assert_called_once_with("runner-test", ["A", "B"])
        assert len(sent) == 1
        subject, body = sent[0]
        assert "A" in body and "B" in body and "UTC" in body
        assert "https://github.com/owner/repo/actions/runs/42" in body
        assert "cookie" not in body.lower() and "password" not in body.lower()
        # no signin POST was attempted, and the task fails as login-exhausted
        assert [c for c in client.calls if c[0] in ("acquire", "record")] == []
        assert task.login_exhausted is True

    def test_not_first_sends_no_email(self, pool, monkeypatch):
        sent = []
        monkeypatch.setattr(
            "javdb.integrations.notify.email.send_email",
            lambda *a, **kw: sent.append(1) or True,
        )
        coord, workers = _coordinator(["A", "B"], _blocked_client(first=False))
        _handle(coord, workers)
        assert sent == []

    def test_a_failing_email_is_logged_and_the_run_continues(self, pool, monkeypatch):
        def boom(*a, **kw):
            raise RuntimeError("smtp down")
        monkeypatch.setattr("javdb.integrations.notify.email.send_email", boom)
        coord, workers = _coordinator(["A", "B"], _blocked_client())
        task = _handle(coord, workers)  # must not raise
        assert task.login_exhausted is True

    def test_pin_mode_never_alerts(self, pool):
        client = _blocked_client()
        coord, workers = _coordinator(["A", "B"], client, pin="A")
        coord._login_and_verify = lambda w, **kw: (False, None)
        _handle(coord, workers)
        client.report_all_blocked.assert_not_called()

    def test_dry_run_never_alerts(self, pool):
        client = _blocked_client()
        coord, workers = _coordinator(["A", "B"], client)
        coord._runtime.login.dry_run = True
        _handle(coord, workers)
        client.report_all_blocked.assert_not_called()

    def test_an_unreachable_directory_never_alerts(self, pool):
        client = RecordingClient(_directory())
        client.get_state = MagicMock(side_effect=LoginStateUnavailable("down"))
        client.report_all_blocked = MagicMock()
        coord, workers = _coordinator(["A", "B"], client)
        coord._login_and_verify = lambda w, **kw: (False, None)
        _handle(coord, workers)
        client.report_all_blocked.assert_not_called()

    def test_one_unblocked_proxy_means_no_alert(self, pool):
        client = _blocked_client(blocked={"A": NOW + 3_600_000})
        coord, workers = _coordinator(["A", "B"], client)
        coord._login_and_verify = lambda w, **kw: (False, None)
        _handle(coord, workers)
        client.report_all_blocked.assert_not_called()

    def test_budget_exhaustion_never_alerts(self, pool):
        client = _blocked_client()
        coord, workers = _coordinator(["A", "B"], client)
        ctx = coord._runtime.login
        ctx.login_total_budget = 1
        ctx.login_total_attempts = 1
        _handle(coord, workers)
        client.report_all_blocked.assert_not_called()


def test_backfill_subscription_and_test_workflows_map_smtp():
    from pathlib import Path

    import yaml

    expected = {
        "VAR_SMTP_SERVER": "${{ secrets.SMTP_SERVER }}",
        "VAR_SMTP_PORT": "${{ vars.SMTP_PORT }}",
        "VAR_SMTP_USER": "${{ secrets.SMTP_USER }}",
        "VAR_SMTP_PASSWORD": "${{ secrets.SMTP_PASSWORD }}",
        "VAR_EMAIL_FROM": "${{ secrets.EMAIL_FROM }}",
        "VAR_EMAIL_TO": "${{ secrets.EMAIL_TO }}",
    }
    root = Path(__file__).resolve().parents[2] / ".github" / "workflows"
    for name in ("BackfillTorrentQuality.yml", "SubscriptionMonitor.yml", "TestIngestion.yml"):
        doc = yaml.safe_load((root / name).read_text(encoding="utf-8"))
        steps = [
            step for job in doc["jobs"].values() for step in job.get("steps", [])
            if step.get("name") == "Generate config.py from GitHub Variables and Secrets"
        ]
        assert len(steps) == 1, name
        env = steps[0]["env"]
        for key, value in expected.items():
            assert env.get(key) == value, f"{name}: {key} is {env.get(key)!r}"


# ── review fixes: C1 (limit inside the sweep), I1 (own-proxy order), M1, I2 ──


class TestProcessLimitInsideTheSweep:
    @pytest.mark.parametrize("reason", ["transport", "get_challenge", "cf_challenge"])
    def test_a_failing_pool_is_never_swept_beyond_three_proxies(self, reason):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B", "C", "D", "E"], client)
        seen = _fake_login(coord, [(False, reason)] * 5)
        (wid, parked), _, _ = _sweep(coord)
        assert (wid, parked) == (None, False)
        assert [p for p, _ in seen] == ["A", "B", "C"]
        assert PROCESS_LOGIN_LEDGER.candidates_tried == {"A", "B", "C"}


class TestOwnProxyFollowsTheCandidateOrder:
    def _handle(self, coord, workers, idx):
        task = SimpleNamespace(
            entry_index="1/10", failed_proxies=set(), login_verified_after_refresh=False,
            meta={"video_code": "ABC-001"},
        )
        q = queue.Queue()
        coord.handle_login_required(workers[idx], task, "ABC-001", q, queue.Queue())
        return task, q

    def test_the_last_success_proxy_logs_in_first_even_when_another_worker_hit_the_wall(self):
        client = RecordingClient(_directory(last_success="A"))
        coord, workers = _coordinator(["A", "B", "C", "D", "E"], client)
        seen = _fake_login(coord, [(True, None)])
        _, q = self._handle(coord, workers, 4)  # worker E hit the login wall
        assert [p for p, _ in seen] == ["A"]
        assert coord.logged_in_worker_id == workers[0].worker_id
        assert not q.empty()

    def test_a_worker_that_is_first_in_order_still_logs_in_on_its_own_proxy(self):
        client = RecordingClient(_directory(last_success="E"))
        coord, workers = _coordinator(["A", "B", "C", "D", "E"], client)
        seen = _fake_login(coord, [(True, None)])
        self._handle(coord, workers, 4)
        assert [p for p, _ in seen] == ["E"]

    def test_the_wall_worker_is_not_excluded_from_the_sweep_in_auto_mode(self):
        client = RecordingClient(_directory(last_success="A"))
        coord, workers = _coordinator(["A", "B"], client)
        seen = _fake_login(coord, [(False, "transport"), (False, "transport")])
        self._handle(coord, workers, 1)  # worker B; A fails, then B itself may still be tried
        assert [p for p, _ in seen] == ["A", "B"]


def test_a_stale_failure_reason_does_not_leak_into_the_next_attempt(monkeypatch):
    from javdb.spider.fetch import session as session_mod

    ctx = LoginRunState()
    ctx.last_login_failure_reason = "cf_challenge"
    runtime = SimpleNamespace(login=ctx, services=SimpleNamespace(proxy_pool=None))
    monkeypatch.setattr(session_mod, "_resolve_runtime", lambda r: runtime)
    monkeypatch.setattr(session_mod, "_login_state", lambda r: ctx)
    monkeypatch.setattr(session_mod, "_runtime_services", lambda r: runtime.services)
    monkeypatch.setattr(session_mod, "LOGIN_FEATURE_AVAILABLE", False)  # early return
    assert session_mod.attempt_login_refresh(explicit_proxy_name="B", runtime=runtime) == (False, None, None)
    assert ctx.last_login_failure_reason is None


# ── Codex review of #359 ────────────────────────────────────────────────────


class _BlockingClient(RecordingClient):
    """A Worker stand-in whose block list grows when a cf_challenge is recorded."""

    def record_attempt(self, holder, proxy, outcome, reason=None):
        if reason == "cf_challenge":
            blocked = dict(self.directory.login_blocked)
            blocked[proxy] = NOW + 3_600_000
            self.directory = _directory(blocked=blocked)
        return super().record_attempt(holder, proxy, outcome, reason)


class TestAlertAfterTheSweepBlocksTheLastProxy:
    def test_the_alert_fires_when_the_sweep_itself_blocks_every_proxy(self, pool, monkeypatch):
        sent = []
        monkeypatch.setattr(
            "javdb.integrations.notify.email.send_email",
            lambda subject, body, **kw: sent.append(body) or True,
        )
        client = _BlockingClient(_directory())
        client.report_all_blocked = MagicMock(
            return_value=ReportAllBlockedResult(True, True, NOW + 3_600_000, NOW),
        )
        coord, workers = _coordinator(["A", "B"], client)
        _fake_login(coord, [(False, "cf_challenge"), (False, "cf_challenge")])
        task = _handle(coord, workers)
        assert task.login_exhausted is True
        client.report_all_blocked.assert_called_once_with("runner-test", ["A", "B"])
        assert len(sent) == 1

    def test_no_alert_when_the_sweep_leaves_a_proxy_unblocked(self, pool):
        client = _BlockingClient(_directory())
        client.report_all_blocked = MagicMock()
        coord, workers = _coordinator(["A", "B"], client)
        _fake_login(coord, [(False, "cf_challenge"), (False, "transport")])
        _handle(coord, workers)
        client.report_all_blocked.assert_not_called()


class TestAdoptionSkipsExitedWorkers:
    def test_a_cookie_published_through_an_exited_worker_is_not_adopted(self):
        newer = LoginStateGetResult(
            proxy_name="B", cookie="peer-cookie", version=5, last_verified_at=1,
            has_active_lease=False, server_time_ms=NOW,
            last_success_proxy="B", login_blocked={},
        )
        client = RecordingClient(_directory(), newer_after_lease=newer)
        coord, workers = _coordinator(["A", "B"], client)
        workers[1]._started = SimpleNamespace(is_set=lambda: True)
        workers[1].is_alive = lambda: False  # B hit its task cap and exited
        seen = _fake_login(coord, [(True, None)])
        (wid, parked), _, q = _sweep(coord)
        assert [p for p, _ in seen] == ["A"]  # logs in on a live proxy instead
        assert workers[1]._handler.config.javdb_session_cookie == ""
        assert coord.logged_in_worker_id != workers[1].worker_id


class TestOwnProxyUsesTheSameRetryRules:
    def test_a_captcha_failure_on_the_first_candidate_retries_the_same_proxy(self):
        client = RecordingClient(_directory(last_success="E"))
        coord, workers = _coordinator(["A", "E"], client)
        seen = _fake_login(coord, [(False, "captcha"), (True, None)])
        task = SimpleNamespace(
            entry_index="1/10", failed_proxies=set(), login_verified_after_refresh=False,
            meta={"video_code": "ABC-001"},
        )
        coord.handle_login_required(workers[1], task, "ABC-001", queue.Queue(), queue.Queue())
        assert [p for p, _ in seen] == ["E", "E"]
        assert coord.logged_in_worker_id == workers[1].worker_id


class TestAdoptWhenTheProcessLimitLeavesNoCandidate:
    def test_a_peer_cookie_is_adopted_even_when_this_process_may_not_log_in(self):
        newer = LoginStateGetResult(
            proxy_name="D", cookie="peer-cookie", version=7, last_verified_at=1,
            has_active_lease=False, server_time_ms=NOW,
            last_success_proxy="D", login_blocked={},
        )
        client = RecordingClient(newer)
        coord, workers = _coordinator(["A", "B", "C", "D"], client)
        PROCESS_LOGIN_LEDGER.candidates_tried.update({"A", "B", "C"})
        for name in ("A", "B", "C"):
            PROCESS_LOGIN_LEDGER.attempts_per_proxy[name] = lc_mod.LOGIN_ATTEMPTS_PER_PROXY_LIMIT
        seen = _fake_login(coord, [])
        (wid, parked), task, q = _sweep(coord)
        assert parked is True and seen == []
        assert workers[3]._handler.config.javdb_session_cookie == "peer-cookie"
        assert coord.logged_in_worker_id == workers[3].worker_id
        assert q.get_nowait() is task
        assert "acquire" not in client.kinds()  # no lease was needed to adopt

    def test_no_peer_cookie_still_ends_as_a_normal_exhausted_sweep(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B", "C", "D"], client)
        PROCESS_LOGIN_LEDGER.candidates_tried.update({"A", "B", "C"})
        for name in ("A", "B", "C"):
            PROCESS_LOGIN_LEDGER.attempts_per_proxy[name] = lc_mod.LOGIN_ATTEMPTS_PER_PROXY_LIMIT
        (wid, parked), _, _ = _sweep(coord)
        assert (wid, parked) == (None, False)


# ── CodeRabbit review of #359 (coordinator) ─────────────────────────────────


class TestSlotReservationAtTheLogin:
    def test_the_real_login_refuses_a_fourth_proxy(self):
        client = RecordingClient(_directory())
        coord, workers = _coordinator(["A", "B", "C", "D"], client)
        PROCESS_LOGIN_LEDGER.candidates_tried.update({"A", "B", "C"})
        called = []
        coord._do_login_for_proxy = lambda *a, **k: called.append(1) or (False, None, None)
        assert coord._login_and_verify(workers[3]) == (False, None)
        assert called == []  # another coordinator took the last slot: no POST

    def test_pinned_mode_is_not_limited(self):
        client = RecordingClient(_directory())
        coord, workers = _coordinator(["A", "B", "C", "D"], client, pin="D")
        PROCESS_LOGIN_LEDGER.candidates_tried.update({"A", "B", "C"})
        called = []
        coord._do_login_for_proxy = lambda *a, **k: called.append(1) or (False, None, None)
        coord._login_and_verify(workers[3])
        assert called == [1]


class TestAlertSkippedWhenTheBudgetIsSpent:
    def test_a_sweep_that_spends_the_last_budget_and_blocks_the_pool_sends_no_alert(self, pool):
        client = _BlockingClient(_directory())
        client.report_all_blocked = MagicMock()
        coord, workers = _coordinator(["A", "B"], client)
        coord._runtime.login.login_total_budget = 1
        _fake_login(coord, [(False, "cf_challenge")])
        # the fake does not bump login_total_attempts; mirror what a real attempt does
        orig = coord._login_and_verify

        def spend(worker, **kw):
            coord._runtime.login.login_total_attempts += 1
            return orig(worker, **kw)

        coord._login_and_verify = spend
        _handle(coord, workers)
        client.report_all_blocked.assert_not_called()


class TestOneLeasePerCandidate:
    def test_same_proxy_retries_keep_the_first_lease(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A"], client)
        seen = _fake_login(coord, [(False, "captcha"), (False, "captcha"), (True, None)])
        (wid, _), _, _ = _sweep(coord)
        assert wid == 0
        assert [c for c in client.calls if c[0] == "acquire"] == [("acquire", "A", 300_000)]
        assert client.kinds().count("release") == 1
        assert client.kinds().count("record") == 3  # every outcome recorded
        # all attempts share one deadline
        assert len({d for _, d in seen}) == 1

    def test_no_new_same_proxy_attempt_after_the_deadline(self, monkeypatch):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B"], client)
        seen = _fake_login(coord, [(False, "captcha"), (True, None)])
        real = time.monotonic
        clock = {"t": 0.0}
        monkeypatch.setattr(lc_mod.time, "monotonic", lambda: clock["t"])
        orig_login = coord._login_and_verify

        def advancing(worker, **kw):
            clock["t"] += lc_mod.LOGIN_LEASE_DEADLINE_SEC + 1  # the first attempt eats the budget
            return orig_login(worker, **kw)

        coord._login_and_verify = advancing
        _sweep(coord)
        assert [p for p, _ in seen][0] == "A" and [p for p, _ in seen].count("A") == 1


class TestLeaseClockIsConservative:
    def test_the_deadline_counts_from_before_the_lease_request(self, monkeypatch):
        client = RecordingClient(_directory())
        clock = {"t": 100.0}
        orig_acquire = client.acquire_lease

        def slow_acquire(*a, **k):
            clock["t"] += 5.0  # the lease response takes 5 s to arrive
            return orig_acquire(*a, **k)

        client.acquire_lease = slow_acquire
        monkeypatch.setattr(lc_mod.time, "monotonic", lambda: clock["t"])
        coord, _ = _coordinator(["A"], client)
        seen = _fake_login(coord, [(True, None)])
        _sweep(coord)
        assert seen[0][1] == 100.0 + lc_mod.LOGIN_LEASE_DEADLINE_SEC


class TestGetChallengeStopsTheProxyEverywhere:
    def test_the_stale_session_login_applies_the_same_stop_rule(self):
        client = RecordingClient(_directory())
        coord, workers = _coordinator(["A", "B"], client)
        ctx = coord._runtime.login

        def fake(worker, **kw):
            ctx.last_login_failure_reason = "get_challenge"
            ctx.login_attempts_per_proxy[worker.proxy_name] = ctx.login_attempts_per_proxy.get(worker.proxy_name, 0) + 1
            return False, None

        coord._login_and_verify = fake
        task = SimpleNamespace(entry_index="1/1", failed_proxies=set(), login_exhausted=False)
        verified, _, parked = coord._login_and_verify_with_lease(workers[0], task, queue.Queue())
        assert (verified, parked) == (False, False)
        assert ctx.login_attempts_per_proxy["A"] == lc_mod.LOGIN_ATTEMPTS_PER_PROXY_LIMIT


class TestPinnedSweepRecordsTheRealProxy:
    def test_a_challenged_signin_blocks_the_pinned_proxy_before_the_lease_is_released(self):
        client = RecordingClient(_directory())
        coord, _ = _coordinator(["A", "B"], client, pin="A")

        def fake_find(exclude=None, deadline=None):
            coord._login_state().last_login_failure_reason = "cf_challenge"
            return None, None

        coord._find_and_login_next_worker = fake_find
        task = SimpleNamespace(entry_index="1/1", failed_proxies=set(), login_exhausted=False)
        # B hit the wall, but the pin sends the login through A.
        coord._find_and_login_next_worker_with_lease(set(), task, queue.Queue(), "B")
        assert client.calls.count(("record", "A", "failure", "cf_challenge")) == 1
        assert not [c for c in client.calls if c[0] == "record" and c[1] == "B"]
        assert client.kinds().index("record") < client.kinds().index("release")


class TestCooldownStopsSameProxyRetries:
    def test_a_failure_that_trips_the_cross_runner_cooldown_ends_the_retries(self):
        import time as _time

        now_ms = int(_time.time() * 1000)

        class CoolingClient(RecordingClient):
            def record_attempt(self, holder, proxy, outcome, reason=None):
                super().record_attempt(holder, proxy, outcome, reason)
                # the Worker's failure budget is spent: cooldown starts now
                return RecordAttemptResult(3, 3, now_ms + 60_000, now_ms)

        client = CoolingClient(_directory())
        coord, _ = _coordinator(["A"], client)
        seen = _fake_login(coord, [(False, "captcha")] * 3)
        _sweep(coord)
        assert [p for p, _ in seen] == ["A"]  # no second attempt under the cooldown


class TestPinnedSweepHonoursTheLeaseDeadline:
    def test_the_pinned_login_gets_a_deadline_counted_from_before_the_lease_request(self, monkeypatch):
        client = RecordingClient(_directory())
        clock = {"t": 50.0}
        orig_acquire = client.acquire_lease

        def slow_acquire(*a, **k):
            clock["t"] += 3.0
            return orig_acquire(*a, **k)

        client.acquire_lease = slow_acquire
        monkeypatch.setattr(lc_mod.time, "monotonic", lambda: clock["t"])
        coord, _ = _coordinator(["A", "B"], client, pin="A")
        seen = _fake_login(coord, [(False, "other")])
        task = SimpleNamespace(entry_index="1/1", failed_proxies=set(), login_exhausted=False)
        coord._find_and_login_next_worker_with_lease(set(), task, queue.Queue(), "B")
        assert seen == [("A", 50.0 + lc_mod.LOGIN_LEASE_DEADLINE_SEC)]
