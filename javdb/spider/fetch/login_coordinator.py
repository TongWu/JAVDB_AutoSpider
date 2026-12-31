"""Shared login-queue routing and login coordination for parallel workers.

Used by ``ProxyWorker`` (spider), ``BackfillWorker`` (migration), and
``AlignWorker`` (inventory alignment) — single source of truth for all
login retry / proxy-switch / budget logic.

When the cross-runtime ``GlobalLoginState`` Durable Object is configured
(the runtime login-state client is not ``None``), all calls into
:meth:`_login_and_verify` are wrapped in a DO ``acquire_lease`` ↔
``release_lease`` mutex so that **at most one runner globally** performs
the actual login at a time.  Runners that lose the race **park** the
offending tasks in :attr:`LoginCoordinator._pending_login_tasks` and a
background daemon (`_poll_login_state_loop`) re-dispatches them once the
winning runner publishes the fresh cookie to the DO — meanwhile the rest
of the worker pool continues processing non-login tasks unimpeded.

Fail-open contract: when the DO is unreachable the coordinator silently
falls back to the legacy per-runner behaviour; nothing in this module
ever raises a ``LoginStateUnavailable`` to the caller.
"""

from __future__ import annotations

import os
import queue as queue_module
import threading
import time
import types
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Optional, Tuple

import javdb.spider.runtime.state as state
from javdb.spider.runtime.login_ledger import PROCESS_LOGIN_LEDGER
from javdb.proxy.coordinator.login_state_client import (
    LoginStateUnavailable,
)
from javdb.spider.fetch.session import (
    _publish_login_state_to_do,
    _sync_refreshed_cookie_to_explicit_api_store,
    attempt_login_refresh,
    persist_refreshed_cookie_to_config_file,
    verify_login_via_fixed_pages,
)
from javdb.spider.runtime.config import (
    LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
    LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH,
    LOGIN_VERIFICATION_URLS,
    PROXY_POOL,
)
from javdb.infra.logging import get_logger

logger = get_logger(__name__)


def _github_run_url() -> str:
    """URL of the current GitHub Actions run, or ``""`` outside Actions."""
    server = os.environ.get("GITHUB_SERVER_URL")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    return f"{server}/{repo}/actions/runs/{run_id}" if server and repo and run_id else ""


# ── Cross-runtime DO tuning ──────────────────────────────────────────────
# Lease TTL (ADR-063 D8): 300 s, the Worker's maximum, because a login with
# captcha retries can take minutes.  Each login gets a deadline inside it
# (LOGIN_LEASE_DEADLINE_SEC); a crashed process still frees the lease on TTL.
_DO_LEASE_TTL_MS = 300_000
# ADR-063 D8: no new login attempt or signin POST starts this long after the
# lease was requested.  Best effort: requests already in flight are not cut
# short, so the 60 s up to the 300 s TTL is only a margin, not a guarantee.
LOGIN_LEASE_DEADLINE_SEC = 240
# ADR-063 D7: at most this many distinct proxies attempt a login per Python
# process when LOGIN_PROXY_NAME is empty (a hard-coded bound, not config).
LOGIN_PROXY_CANDIDATE_LIMIT = 3
# Poll interval for the parked-task dispatcher.  Three seconds keeps
# perceived latency low for the user-facing tasks waiting on a re-login,
# while staying well within Cloudflare's free-tier request budget (a
# typical run parks ≤ a handful of tasks for a few seconds at most).
_POLL_INTERVAL_SEC = 3.0
# After the parked queue drains, the poll thread keeps running for this
# many idle iterations before exiting — so a quick succession of
# park-then-dispatch-then-park does not pay the thread spawn cost twice.
_POLL_IDLE_ITERATIONS_BEFORE_EXIT = 5
_POLL_MAX_CONSECUTIVE_GET_STATE_FAILURES = 3
# Polls with no new DO version after which parked tasks are re-dispatched
# even while ``has_active_lease`` is still True: one lease TTL.  Covers a
# holder that crashed (its lease must have expired by then) without relying
# on the DO to report an expired lease as inactive; ``acquire_lease`` decides.
_POLL_STALE_LEASE_TICKS = int(_DO_LEASE_TTL_MS / 1000 / _POLL_INTERVAL_SEC)


from javdb.spider.fetch.utils import (  # noqa: E402
    task_worker_ctx as _task_worker_ctx,
)


def _get_login_verified(task) -> bool:
    """Read ``task.login_verified_after_refresh`` defensively.

    The coordinator is duck-typed — callers may pass :class:`EngineTask` or
    legacy tasks (e.g. ``DetailTask``) that do not declare the flag.  A
    direct attribute access would raise :class:`AttributeError` and abort
    the login state machine halfway through.
    """
    return bool(getattr(task, "login_verified_after_refresh", False))


def _set_login_verified(task, value: bool) -> None:
    """Write ``task.login_verified_after_refresh``.

    See :func:`_get_login_verified` for the duck-typing rationale on reads.
    Writes use a direct attribute assignment — if the task type restricts
    attributes via ``__slots__`` the resulting :class:`AttributeError`
    should surface so the misconfiguration is noticed rather than silently
    dropping the verified flag.
    """
    task.login_verified_after_refresh = value


# ---------------------------------------------------------------------------
# Low-level helpers (shared across all parallel workers)
# ---------------------------------------------------------------------------


def requeue_front(q: queue_module.Queue, item) -> None:
    """Put *item* at the front of a Queue so it gets picked up next.

    For priority queues (``_is_priority_queue``), a regular ``put()`` is used
    instead — the item's ``priority`` field already determines dequeue order.
    """
    if getattr(q, '_is_priority_queue', False):
        q.put(item)
        return
    with q.mutex:
        q.queue.appendleft(item)
        q.not_empty.notify()


def use_login_queue_priority(
    login_proxy_name: Optional[str],
    worker_proxy_name: str,
    logged_in_worker_id: Optional[int],
    worker_id: int,
) -> bool:
    """True if this worker should drain ``login_queue`` before the shared task queue."""
    if logged_in_worker_id is not None and logged_in_worker_id == worker_id:
        return True
    if login_proxy_name and worker_proxy_name == login_proxy_name:
        return True
    return False


def should_delegate_login_task(
    login_proxy_name: Optional[str],
    worker_proxy_name: str,
) -> bool:
    """True if login-required work must be forwarded to the named login proxy worker."""
    return bool(login_proxy_name and worker_proxy_name != login_proxy_name)


# ---------------------------------------------------------------------------
# LoginCoordinator — the shared login state machine
# ---------------------------------------------------------------------------


class LoginCoordinator:
    """Shared login retry / proxy-switch / budget state machine.

    Each parallel orchestrator (spider, backfill, alignment) creates its own
    ``LoginCoordinator`` instance.  All workers within that orchestrator share
    the same instance, ensuring coordinated login across proxies.

    Workers must expose these attributes (duck-typed)::

        worker_id:    int
        proxy_name:   str
        proxy_config: dict
        _handler.config.javdb_session_cookie   (writable)

    Tasks must expose::

        entry_index:    str
        failed_proxies: set
    """

    def __init__(
        self,
        all_workers: list,
        login_proxy_name: str | None = None,
        lock: threading.Lock | None = None,
        runtime=None,
    ):
        self._lock = lock or threading.Lock()
        self._all_workers = all_workers
        self._login_proxy_name = login_proxy_name
        self._runtime = runtime or state.get_active_runtime()
        self.logged_in_worker_id: int | None = None
        # Cookies other workers must not borrow: rejected by a login wall, or
        # from a login that is not verified yet.
        self.unshared_cookies: set[str | None] = set()
        # Tasks parked while another runner holds the DO re-login lease.
        # Each entry is ``(worker_proxy_name, task, login_queue)`` so the
        # poller knows where to re-dispatch once the winning runner
        # publishes a fresh cookie.  Always touched while holding
        # ``self._lock``.
        self._pending_login_tasks: Deque[
            Tuple[str, object, queue_module.Queue]
        ] = deque()
        # Daemon thread that drains :attr:`_pending_login_tasks`; lazily
        # started on first park, exits on its own after a few idle
        # iterations.  Touched only while holding ``self._lock`` for
        # creation; the thread itself uses ``self._lock`` to mutate state.
        self._poll_thread: Optional[threading.Thread] = None
        # Signals :meth:`_poll_login_state_loop` to exit promptly.  The
        # loop waits on this Event in place of a bare ``time.sleep`` so a
        # stop request interrupts the poll cadence immediately instead of
        # blocking for the full interval.  Used for graceful shutdown and
        # by tests to join the daemon deterministically.
        self._stop_polling = threading.Event()
        # P2-C — wall-clock ms epoch until which the cross-runner login
        # pool is in cooldown after repeated failures crossed the
        # Worker-side ``LOGIN_COOLDOWN_THRESHOLD`` inside
        # ``LOGIN_COOLDOWN_WINDOW_SEC``.  When non-zero and in the future,
        # this coordinator attempts no login: a ``LoginRequired`` task is
        # parked only while a peer holds the lease, otherwise it is failed
        # as login-exhausted (BFR-052).  ``0`` means "no cooldown".
        # Always read/written under ``self._lock``.
        self._cooldown_until_ms: int = 0
        # ADR-063: Worker view (last_success_proxy, login_blocked) read once
        # per login decision; cleared on entry to ``handle_login_required``.
        self._directory = None
        self._directory_loaded = False

    @property
    def lock(self) -> threading.Lock:
        """Expose the lock for ``_get_next_task`` synchronization."""
        return self._lock

    def _login_state(self):
        if self._runtime is not None:
            return self._runtime.login
        return state.get_legacy_login_context()

    def _services(self):
        if self._runtime is not None:
            return self._runtime.services
        return state.get_legacy_runtime_services()

    def _login_state_client(self):
        services = self._services()
        return services.login_state_client

    def _holder_id(self) -> str:
        if self._runtime is not None:
            return self._runtime.runner_registry.holder_id
        return state.get_legacy_runtime_holder_id()

    def _shared_request_handler(self):
        services = self._services()
        return services.request_handler

    # -- DO lease / park / poll helpers ------------------------------------

    def _try_acquire_login_lease(self, hint_proxy_name: str) -> Optional[bool]:
        """Try to take the cross-runtime re-login mutex.

        Returns:
            ``True`` when the caller may proceed with a real login attempt
            (DO not configured, lease freshly acquired, or this runner
            already owns it via an idempotent renewal).
            ``False`` when another runner currently owns the lease;
            caller should park the task instead.
            ``None`` when the P2-C cooldown is active, no other runner
            holds the lease and the DO confirms no unadopted cookie: nobody
            will publish a cookie before the cooldown lifts, so the
            caller gives the task up (BFR-052).

        P2-C: even when ``acquired=True``, the response may carry
        ``cooldown_until_ms > server_time_ms`` after the cross-runner
        failure budget was exhausted within the rolling window.  In that
        case we record the cooldown deadline and immediately release the
        lease so other runners aren't blocked.  If the lease was ours
        (no peer logging in) we return ``None`` unless the DO already
        holds a fresher cookie or its state cannot be read (then
        ``False``: park, the poller adopts it or decides); if a peer
        holds it we return ``False`` and the task waits for that peer's
        outcome.
        """
        client = self._login_state_client()
        if client is None:
            return True  # fail-open: pre-DO behaviour
        try:
            result = client.acquire_lease(
                self._holder_id(),
                hint_proxy_name,
                _DO_LEASE_TTL_MS,
            )
        except LoginStateUnavailable as exc:
            logger.warning(
                "DO acquire_lease failed (%s) — proceeding with local login "
                "(fail-open)",
                exc,
            )
            return True
        # P2-C: honour the cooldown signal regardless of who owns the
        # lease.  Caller MUST be holding ``self._lock`` so this update
        # races safely with the poller.
        if (
            result.cooldown_until_ms > 0
            and result.cooldown_until_ms > result.server_time_ms
        ):
            previous = self._cooldown_until_ms
            self._cooldown_until_ms = max(previous, result.cooldown_until_ms)
            if previous != self._cooldown_until_ms:
                logger.warning(
                    "P2-C login cooldown active (until=%d, recent=%d) — "
                    "no login attempt before cooldown lifts",
                    self._cooldown_until_ms,
                    result.recent_attempt_count,
                )
            # Release any lease we may have just acquired so peer runners
            # observing the same cooldown can still drain their queues
            # (the cooldown is informational; the lease is still
            # exclusive).  Best-effort — failure here is harmless.
            if result.acquired:
                try:
                    client.release_lease(self._holder_id())
                except LoginStateUnavailable:
                    pass
                # A peer may already have published a cookie we have not
                # adopted yet: park so the poller injects it.
                return False if self._peer_cookie_published(client) else None
            return False
        if result.acquired:
            return True
        logger.info(
            "DO re-login lease held by %s (target=%s, expires_in=%dms) — "
            "parking task and waiting for the winner to publish",
            result.holder_id,
            result.target_proxy_name,
            max(0, result.lease_expires_at - result.server_time_ms),
        )
        return False

    def _peer_cookie_published(self, client) -> bool:
        """True when the DO holds a cookie newer than our local version.

        False when the state cannot be read: with the cooldown active and
        the lease ours, the task fails fast (owner decision) rather than
        parking on a DO we cannot read.
        """
        try:
            snapshot = client.get_state()
        except LoginStateUnavailable:
            return False
        local_version = self._login_state().current_login_state_version or 0
        return (
            type(snapshot.version) is int
            and snapshot.version > local_version
            and bool(snapshot.cookie)
        )

    def _record_login_attempt(
        self,
        proxy_name: str,
        outcome: str,
        reason: str | None = None,
    ) -> None:
        """P2-C — best-effort `record_attempt` after each login attempt.

        Called from the lease-aware wrappers regardless of whether the
        attempt succeeded.  Uses the post-append ``cooldown_until_ms``
        from the response to update the local cooldown clock so a
        subsequent local-only ``handle_login_required`` (no DO acquire
        between calls) still parks correctly.  Never raises — the
        cooldown is a soft signal and a missed record is harmless.
        """
        client = self._login_state_client()
        if client is None:
            return
        try:
            if reason is None:
                result = client.record_attempt(
                    self._holder_id(), proxy_name, outcome,
                )
            else:
                result = client.record_attempt(
                    self._holder_id(), proxy_name, outcome, reason=reason,
                )
        except LoginStateUnavailable as exc:
            logger.debug(
                "DO record_attempt(%s) failed (%s) — ignored", outcome, exc,
            )
            return
        except Exception as exc:  # noqa: BLE001 — never break callers on bookkeeping
            logger.debug(
                "DO record_attempt(%s) raised unexpectedly (%s) — ignored",
                outcome, exc,
            )
            return
        # ``result`` may be a MagicMock or any duck-typed object in tests;
        # coerce to int defensively so a non-numeric attribute can't
        # break the post-attempt path.  A failed coercion just skips
        # the cooldown update — no harm, the next acquire will resync
        # against the DO's authoritative view anyway.
        try:
            cooldown = int(result.cooldown_until_ms)
            server_now = int(result.server_time_ms)
        except (AttributeError, TypeError, ValueError):
            return
        if cooldown > server_now:
            self._cooldown_until_ms = max(
                self._cooldown_until_ms, cooldown,
            )

    def _release_login_lease(self) -> None:
        """Best-effort release of the DO re-login mutex.

        Safe to call even when the lease was never acquired (DO not
        configured, or another runner already reclaimed an expired lease).
        Errors are swallowed — the lease will time out on its own at
        worst.
        """
        client = self._login_state_client()
        if client is None:
            return
        try:
            client.release_lease(self._holder_id())
        except LoginStateUnavailable as exc:
            logger.warning(
                "DO release_lease failed (%s) — relying on TTL for cleanup",
                exc,
            )

    def _reacquire_and_publish(
        self, actual_proxy_name: str, cookie: str,
    ) -> None:
        """Best-effort re-acquire → publish for a deferred cookie.

        Called after login succeeded on a proxy different from the
        original lease's ``target_proxy_name``.  Uses the raw client API
        (not :meth:`_try_acquire_login_lease`) to avoid cooldown/park
        side effects — the login already succeeded, we just need to
        broadcast.
        """
        client = self._login_state_client()
        if client is None:
            return
        try:
            result = client.acquire_lease(
                self._holder_id(),
                actual_proxy_name,
                _DO_LEASE_TTL_MS,
            )
        except LoginStateUnavailable as exc:
            logger.warning(
                "Re-acquire lease failed for deferred publish (proxy=%s): %s "
                "— cookie works locally, other runners may re-login "
                "independently",
                actual_proxy_name, exc,
            )
            return
        if not result.acquired:
            logger.warning(
                "Re-acquire lease denied for deferred publish (proxy=%s, "
                "holder=%s) — cookie works locally, other runners may "
                "re-login independently",
                actual_proxy_name, result.holder_id,
            )
            return
        try:
            if self._runtime is None:
                _publish_login_state_to_do(actual_proxy_name, cookie)
            else:
                _publish_login_state_to_do(
                    actual_proxy_name, cookie, runtime=self._runtime,
                )
        finally:
            self._release_login_lease()

    def _invalidate_do_state_if_owned(self) -> None:
        """Mark the current published cookie as stale.

        Called when the local logged-in worker observes a fresh login
        wall on a previously-verified session: the cookie we (or another
        runner) published is no longer valid, so other runners should
        stop trusting it ASAP.  Uses the optimistic version lock so we
        never wipe a newer cookie that someone else just published.
        """
        client = self._login_state_client()
        login_ctx = self._login_state()
        version = login_ctx.current_login_state_version
        if client is None or version is None:
            return
        try:
            result = client.invalidate(version)
        except LoginStateUnavailable as exc:
            logger.warning("DO invalidate failed (%s) — ignored", exc)
            return
        if result.invalidated:
            login_ctx.current_login_state_version = result.current_version
            logger.info("DO invalidated stale cookie (new version=%d)", result.current_version)
        else:
            # Stale view: someone else already published a fresher cookie
            # while we were running this branch.  Keep our local version
            # (the version of the cookie we actually hold) so the poller
            # and ``_peer_cookie_published`` still see the newer one as
            # unadopted and inject it.
            logger.info(
                "DO invalidate no-op (current_version=%d > our %d) — "
                "polling will pick up the fresher cookie",
                result.current_version, version,
            )

    def _park_login_task(
        self,
        worker,
        task,
        login_queue: queue_module.Queue,
    ) -> None:
        """Add *task* to the pending queue and ensure the poller is running.

        Caller MUST hold :attr:`_lock`.  After this, the calling worker
        thread should ``return`` immediately — the parked task will be
        re-dispatched to ``login_queue`` by :meth:`_poll_login_state_loop`
        as soon as another runner publishes a fresh cookie to the DO, or
        once the lease is free (or stale) with nothing new published.
        """
        self._pending_login_tasks.append((worker.proxy_name, task, login_queue))
        if self._poll_thread is None or not self._poll_thread.is_alive():
            # Reset the stop flag in case a previous poller was asked to
            # exit — otherwise the freshly spawned thread would see a stale
            # "stop" and quit on its first wait.
            self._stop_polling.clear()
            self._poll_thread = threading.Thread(
                target=self._poll_login_state_loop,
                name="login-state-poller",
                daemon=True,
            )
            self._poll_thread.start()
            logger.info(
                "Started login-state poller (daemon) — %d task(s) parked",
                len(self._pending_login_tasks),
            )

    def _give_up_login_task(self, task, login_queue, proxy_name: str) -> None:
        """Fail *task* as login-exhausted instead of parking it.

        Used when the P2-C cooldown is active and no peer holds the lease:
        waiting would only stall the run until the cooldown lifts and the
        same failing login runs again.  Caller MUST hold :attr:`_lock`.
        """
        logger.warning(
            "%s P2-C login cooldown active and no runner is logging in — "
            "treating task as login failure",
            _task_worker_ctx(task.entry_index, proxy_name),
        )
        task.login_exhausted = True
        task.failed_proxies.add(proxy_name)
        requeue_front(login_queue, task)

    def stop_poller(self, *, timeout: float = 2.0) -> None:
        """Signal the background login-state poller to exit and join it.

        Sets :attr:`_stop_polling` so the loop's interruptible wait returns
        immediately, waits up to *timeout* seconds for the daemon to
        finish, then drops the reference.  Idempotent and safe to call when
        no poller is running — used for graceful runtime shutdown and to
        keep daemon lifetime bounded in tests instead of poking the private
        lifecycle fields directly.
        """
        thread = self._poll_thread
        self._stop_polling.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._lock:
            if self._poll_thread is thread:
                self._poll_thread = None

    def _poll_login_state_loop(self) -> None:
        """Drain :attr:`_pending_login_tasks` as the DO publishes new cookies.

        Periodically polls the GlobalLoginState DO; whenever the observed
        ``version`` advances past our local view, injects the fresh cookie
        into the matching worker's request handler, sets that worker as
        the new ``logged_in_worker_id``, and dispatches every parked task
        to its ``login_queue``.

        P2-C — when the cross-runner login cooldown is active (see
        :attr:`_cooldown_until_ms`), the poller does NOT initiate a
        fresh login attempt. It still polls for a peer-published cookie
        and dispatches immediately if one appears; otherwise it waits for
        the cooldown to expire and re-dispatches parked tasks through the
        normal ``handle_login_required`` flow.

        When the DO reports no new version and no active lease (the holder's
        login failed, or it crashed and the lease expired), or no version
        progress for :data:`_POLL_STALE_LEASE_TICKS` polls, parked tasks are
        also re-dispatched through ``handle_login_required``: this runner then
        takes the lease, re-parks behind a live peer, or gives up.

        Exits after a few consecutive idle ticks once the parked queue is
        empty so the runtime does not leak threads after a brief contention
        episode.  A future park will respawn the thread.
        """
        idle_iterations = 0
        consecutive_get_state_failures = 0
        stale_ticks = 0
        while True:
            # Interruptible sleep: returns immediately when a stop is
            # requested so the daemon does not outlive its coordinator.
            if self._stop_polling.wait(_POLL_INTERVAL_SEC):
                with self._lock:
                    self._poll_thread = None
                logger.debug("Login-state poller stopped on request")
                return

            with self._lock:
                if not self._pending_login_tasks:
                    idle_iterations += 1
                    stale_ticks = 0
                    if idle_iterations >= _POLL_IDLE_ITERATIONS_BEFORE_EXIT:
                        # Drop the reference so the next park will spawn a
                        # fresh thread rather than racing against an exiting one.
                        self._poll_thread = None
                        logger.info(
                            "Login-state poller exiting after %d idle ticks",
                            idle_iterations,
                        )
                        return
                    continue
                idle_iterations = 0
                # P2-C — if we know about an active cooldown, check
                # whether it has expired.  If so, drain parked tasks
                # back to their original ``login_queue`` and clear the
                # cooldown clock so the next ``handle_login_required``
                # cycle proceeds.  We re-queue at the front so the
                # post-cooldown attempts hit the workers as soon as
                # possible.
                now_ms = int(time.time() * 1000)
                if (
                    self._cooldown_until_ms > 0
                    and now_ms >= self._cooldown_until_ms
                ):
                    drained = list(self._pending_login_tasks)
                    self._pending_login_tasks.clear()
                    self._cooldown_until_ms = 0
                    logger.info(
                        "P2-C login cooldown lifted — re-dispatching %d "
                        "parked task(s) to retry login",
                        len(drained),
                    )
                    for _proxy_name, task, login_queue in drained:
                        requeue_front(login_queue, task)
                    continue
                if (
                    self._cooldown_until_ms > 0
                    and now_ms < self._cooldown_until_ms
                ):
                    # Cooldown still parks local login attempts, but keep
                    # checking DO state so a peer-published cookie can
                    # release parked tasks immediately.
                    pass

            client = self._login_state_client()
            if client is None:
                # DO went away mid-flight (extremely unlikely).  Drain the
                # parked tasks back to their original queues so the rest
                # of the run still progresses; treat them as proxy
                # failures and let the normal retry path take over.
                with self._lock:
                    drained = list(self._pending_login_tasks)
                    self._pending_login_tasks.clear()
                    self._poll_thread = None
                for proxy_name, task, login_queue in drained:
                    if hasattr(task, "failed_proxies"):
                        task.failed_proxies.add(proxy_name)
                    requeue_front(login_queue, task)
                logger.warning(
                    "DO disappeared while %d tasks were parked — "
                    "re-dispatched as proxy failures",
                    len(drained),
                )
                return

            try:
                snapshot = client.get_state()
            except LoginStateUnavailable as exc:
                consecutive_get_state_failures += 1
                logger.warning(
                    "Login-state poller: get_state failed (%s) — will retry "
                    "(%d/%d)",
                    exc,
                    consecutive_get_state_failures,
                    _POLL_MAX_CONSECUTIVE_GET_STATE_FAILURES,
                )
                if (
                    consecutive_get_state_failures
                    > _POLL_MAX_CONSECUTIVE_GET_STATE_FAILURES
                ):
                    with self._lock:
                        drained = list(self._pending_login_tasks)
                        self._pending_login_tasks.clear()
                        self._poll_thread = None
                    for proxy_name, task, login_queue in drained:
                        if hasattr(task, "failed_proxies"):
                            task.failed_proxies.add(proxy_name)
                        requeue_front(login_queue, task)
                    logger.warning(
                        "Login-state poller: get_state failed %d consecutive "
                        "time(s); re-dispatched %d parked task(s) as proxy "
                        "failures",
                        consecutive_get_state_failures,
                        len(drained),
                    )
                    return
                continue
            consecutive_get_state_failures = 0

            login_ctx = self._login_state()
            current_version = login_ctx.current_login_state_version or 0
            if type(snapshot.version) is not int:
                # Defensive: the DO contract guarantees an integer version,
                # but a malformed response would otherwise crash the daemon
                # on the comparison below.  Treat it as "no progress".  A
                # strict type check (not ``isinstance``) also rejects bool,
                # which is never a valid version.
                logger.warning(
                    "Login-state poller: DO returned non-integer version "
                    "(%r); treating as no progress",
                    snapshot.version,
                )
                continue
            if snapshot.version <= current_version:
                stale_ticks += 1
                if snapshot.has_active_lease and stale_ticks < _POLL_STALE_LEASE_TICKS:
                    continue
                stale_ticks = 0
                with self._lock:
                    drained = list(self._pending_login_tasks)
                    self._pending_login_tasks.clear()
                for _proxy_name, task, login_queue in drained:
                    requeue_front(login_queue, task)
                if drained:
                    logger.warning(
                        "Login lease %s with no new cookie (version=%d) — "
                        "re-dispatching %d parked task(s) to retry login",
                        "held without progress" if snapshot.has_active_lease else "free",
                        snapshot.version, len(drained),
                    )
                continue
            stale_ticks = 0
            if not snapshot.proxy_name or not snapshot.cookie:
                # Version advanced via an ``invalidate`` (cookie cleared),
                # not a fresh ``publish`` — keep polling for the next
                # publish to come in.
                login_ctx.current_login_state_version = snapshot.version
                continue

            with self._lock:
                login_ctx = self._login_state()
                # Re-check after re-entering the lock: another worker may
                # have raced and published locally already.
                if (login_ctx.current_login_state_version or 0) >= snapshot.version:
                    continue
                login_ctx.current_login_state_version = snapshot.version
                login_ctx.refreshed_session_cookie = snapshot.cookie
                login_ctx.logged_in_proxy_name = snapshot.proxy_name
                self._cooldown_until_ms = 0

                injected_worker_id: Optional[int] = None
                for w in self._all_workers:
                    if w.proxy_name == snapshot.proxy_name:
                        w._handler.config.javdb_session_cookie = snapshot.cookie
                        injected_worker_id = w.worker_id
                        break

                if injected_worker_id is None:
                    tasks_to_retry = list(self._pending_login_tasks)
                    self._pending_login_tasks.clear()
                    logger.warning(
                        "Poller: published proxy '%s' is not in this runner's "
                        "pool — re-dispatching %d parked task(s)",
                        snapshot.proxy_name,
                        len(tasks_to_retry),
                    )
                    for _proxy_name, task, login_queue in tasks_to_retry:
                        requeue_front(login_queue, task)
                    continue

                self.logged_in_worker_id = injected_worker_id
                tasks_to_dispatch = list(self._pending_login_tasks)
                self._pending_login_tasks.clear()

            for _proxy_name, task, login_queue in tasks_to_dispatch:
                if hasattr(task, "failed_proxies"):
                    task.failed_proxies.discard(snapshot.proxy_name)
                _set_login_verified(task, True)
                login_queue.put(task)
            logger.info(
                "Poller: dispatched %d parked task(s) to login_queue after "
                "DO version advanced to %d (proxy=%s)",
                len(tasks_to_dispatch), snapshot.version, snapshot.proxy_name,
            )

    # -- login execution helpers (must hold lock) --------------------------

    def _do_login_for_proxy(self, proxy_config: dict, proxy_name: str, deadline=None):
        """Call ``attempt_login_refresh`` for a specific proxy.

        Always uses the worker's own ``proxy_config`` so the login endpoint
        matches the proxy that will later carry the authenticated requests.
        """
        proxy_for_login = {
            'http': proxy_config.get('http'),
            'https': proxy_config.get('https'),
        }
        proxy_for_login = {k: v for k, v in proxy_for_login.items() if v}
        if not proxy_for_login:
            proxy_for_login = None

        extra = {'deadline': deadline} if deadline is not None else {}
        return attempt_login_refresh(
            explicit_proxies=proxy_for_login,
            explicit_proxy_name=proxy_name,
            spider_uses_proxy=True,
            publish_to_do=False,
            persist_api_store=False,
            persist_config_file=False,
            runtime=self._runtime,
            **extra,
        )

    @staticmethod
    def _persist_accepted_cookie(cookie: str) -> str:
        """Commit durable cookie sinks only after coordinator acceptance."""
        return persist_refreshed_cookie_to_config_file(
            cookie, reload_runtime_config=False
        )

    def _login_and_verify(
        self, worker, *, defer_publish: bool = False, deadline: float | None = None,
    ) -> tuple[bool, str | None]:
        """Run a login refresh on *worker* and verify it via fixed pages.

        Updates the worker's request handler with the new cookie when login
        succeeds.  Verification is performed through the same handler so the
        check uses the very session the spider will subsequently use.

        On verification failure the freshly issued cookie is cleared from
        both the worker's request handler *and* the runtime login state.
        This prevents downstream code
        (e.g. ``fetch_engine`` cookie seeding) from handing a rejected
        cookie to other workers.

        Returns ``(verified, new_cookie)`` where ``verified`` is ``True``
        only when both login and fixed-page verification succeeded.
        """
        limit = None if self._login_proxy_name else LOGIN_PROXY_CANDIDATE_LIMIT
        if not PROCESS_LOGIN_LEDGER.try_reserve(worker.proxy_name, limit):
            # Another coordinator in this process took the last slot.
            logger.warning(
                "[%s] Process login limit (%d proxies) reached; not logging in",
                worker.proxy_name, LOGIN_PROXY_CANDIDATE_LIMIT,
            )
            self._login_state().last_login_failure_reason = "slot_taken"
            return False, None
        if deadline is None:
            success, new_cookie, _ = self._do_login_for_proxy(
                worker.proxy_config, worker.proxy_name,
            )
        else:
            success, new_cookie, _ = self._do_login_for_proxy(
                worker.proxy_config, worker.proxy_name, deadline=deadline,
            )
        if not (success and new_cookie):
            return False, None

        if LOGIN_VERIFICATION_URLS:
            self.unshared_cookies.add(new_cookie)
        worker._handler.config.javdb_session_cookie = new_cookie

        if not LOGIN_VERIFICATION_URLS:
            new_cookie = self._persist_accepted_cookie(new_cookie)
            worker._handler.config.javdb_session_cookie = new_cookie
            if not _sync_refreshed_cookie_to_explicit_api_store(new_cookie):
                logger.error(
                    "Verified refreshed session cookie was not persisted to API store; "
                    "continuing with the current-run cookie"
                )
            if not defer_publish:
                if self._runtime is None:
                    _publish_login_state_to_do(worker.proxy_name, new_cookie)
                else:
                    _publish_login_state_to_do(
                        worker.proxy_name, new_cookie, runtime=self._runtime,
                    )
            return True, new_cookie

        verified = verify_login_via_fixed_pages(
            worker._handler, worker.proxy_name,
            urls=LOGIN_VERIFICATION_URLS,
        )
        if verified:
            self.unshared_cookies.discard(new_cookie)
            new_cookie = self._persist_accepted_cookie(new_cookie)
            worker._handler.config.javdb_session_cookie = new_cookie
            if not _sync_refreshed_cookie_to_explicit_api_store(new_cookie):
                logger.error(
                    "Verified refreshed session cookie was not persisted to API store; "
                    "continuing with the current-run cookie"
                )
            if not defer_publish:
                if self._runtime is None:
                    _publish_login_state_to_do(worker.proxy_name, new_cookie)
                else:
                    _publish_login_state_to_do(
                        worker.proxy_name, new_cookie, runtime=self._runtime,
                    )
            return True, new_cookie

        logger.warning(
            "[%s] Login response succeeded but fixed-page verification failed "
            "— discarding cookie on this worker",
            worker.proxy_name,
        )
        worker._handler.config.javdb_session_cookie = ''
        # This coordinator publishes only after verification succeeds, but the
        # cookie still lives in local globals until we discard it here. Use
        # ``None`` (not an empty string) to match the ``Optional[str]``
        # declaration in ``state.py`` and the other clears in this module.
        login_ctx = self._login_state()
        login_ctx.refreshed_session_cookie = None
        login_ctx.logged_in_proxy_name = None
        request_handler = self._shared_request_handler()
        if request_handler is not None:
            request_handler.config.javdb_session_cookie = ''
        return False, None

    def _worker_for_id(self, worker_id: int):
        for worker in self._all_workers:
            if worker.worker_id == worker_id:
                return worker
        return None

    def _find_and_login_next_worker(
        self, exclude: set | None = None, deadline: float | None = None,
    ) -> tuple[int | None, str | None]:
        """Find the next proxy with remaining budget, login through it.

        On success sets ``logged_in_worker_id`` and updates the winning
        worker's cookie.  Returns ``(worker_id, cookie)`` on success, or
        ``(None, None)`` on failure.

        Publish is always deferred (``defer_publish=True``) so the caller
        can re-acquire the DO lease with the correct ``target_proxy_name``
        before broadcasting.

        Note: this method assumes the caller already holds the DO
        re-login lease (when DO is configured); it does not arbitrate
        per-iteration.  Use :meth:`_find_and_login_next_worker_with_lease`
        from the public ``handle_login_required`` paths.
        """
        exclude = exclude or set()

        for w in self._candidate_order(exclude):
            login_ctx = self._login_state()
            proxy_attempts = login_ctx.login_attempts_per_proxy.get(w.proxy_name, 0)
            login_ctx.login_failures_per_proxy[w.proxy_name] = 0
            logger.info(
                "Switching login proxy to [%s] (logins: %d/%d)",
                w.proxy_name, proxy_attempts, LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
            )
            extra = {} if deadline is None else {'deadline': deadline}
            verified, new_cookie = self._login_and_verify(w, defer_publish=True, **extra)
            if verified:
                self.logged_in_worker_id = w.worker_id
                logger.info(
                    "[%s] Logged in successfully, "
                    "becoming the logged-in worker for login-required pages",
                    w.proxy_name,
                )
                return w.worker_id, new_cookie

        return None, None

    # -- DO-lease-aware wrappers around the private login helpers ----------

    def _login_and_verify_with_lease(
        self,
        worker,
        task,
        login_queue: queue_module.Queue,
    ) -> Tuple[bool, Optional[str], bool]:
        """Run :meth:`_login_and_verify` under the cross-runtime DO lease.

        Returns ``(verified, new_cookie, parked)``:

        - ``parked=True``: the task has been taken care of.  Either the
          lease is held by another runner and ``task`` was added to
          :attr:`_pending_login_tasks` (the poller re-dispatches it), or
          the P2-C cooldown is active with no peer logging in and ``task``
          was failed as login-exhausted (:meth:`_give_up_login_task`).
          Caller MUST ``return`` from :meth:`handle_login_required`
          immediately and MUST NOT requeue the task or mark it as
          failed.
        - ``parked=False``: the local login attempt completed
          (``verified`` may be True or False); existing branch logic
          applies.  Each completed attempt is reported back to the DO
          via ``record_attempt`` so the next acquire across all runners
          sees the up-to-date failure ratio.
        """
        # Measured before the request: the Worker's TTL starts when it grants.
        lease_at = time.monotonic()
        acquired = self._try_acquire_login_lease(worker.proxy_name)
        if acquired is None:
            self._give_up_login_task(task, login_queue, worker.proxy_name)
            return False, None, True
        if not acquired:
            self._park_login_task(worker, task, login_queue)
            return False, None, True
        if not self._login_proxy_name:
            directory = self._login_directory(refresh=True)
            if self._adopt_if_newer(directory, task, login_queue):
                return False, None, True  # task handled; lease released
            if self._is_login_blocked(worker.proxy_name):
                self._release_login_lease()
                return False, None, False
        verified, new_cookie = False, None
        try:
            verified, new_cookie = self._login_and_verify(
                worker, deadline=lease_at + LOGIN_LEASE_DEADLINE_SEC,
            )
            # ADR-063 D8: record BEFORE releasing, so no peer can try the same
            # proxy before a cf_challenge block lands.
            self._record_after_login(worker.proxy_name, verified)
        finally:
            self._release_login_lease()
        return verified, new_cookie, False

    def _maybe_alert_all_blocked(self) -> None:
        """ADR-063 D9: one email per blocked episode when no proxy may log in.

        Auto mode, a login page waiting, and the Worker listing every pool
        proxy as blocked.  The Worker answers ``first`` once per episode, so
        all processes and runners together send one email.  Never raises.
        """
        login_ctx = self._login_state()
        if self._login_proxy_name or getattr(login_ctx, "dry_run", False):
            return
        if self._budget_spent(login_ctx):
            return  # the run chose to stop; an exhausted budget is not a block episode
        directory = self._login_directory()
        pool = [str(p["name"]) for p in PROXY_POOL if isinstance(p, dict) and p.get("name")]
        if directory is None or not pool:
            return
        if not all(self._is_login_blocked(name) for name in pool):
            return
        client = self._login_state_client()
        try:
            result = client.report_all_blocked(self._holder_id(), pool)
        except Exception as exc:  # noqa: BLE001 — an alert must never break a run
            logger.warning("report_all_blocked failed (%s) — no alert sent", exc)
            return
        if not result.first:
            return
        try:
            from javdb.integrations.notify.email import send_email  # lazy: sets up logging

            lines = [
                "Every proxy JavDB login may use is blocked by Cloudflare, so "
                "login-required pages cannot be fetched.",
                "",
            ]
            for name in pool:
                until = datetime.fromtimestamp(
                    directory.login_blocked[name] / 1000, tz=timezone.utc,
                )
                lines.append(f"- {name}: blocked until {until:%Y-%m-%d %H:%M:%S} UTC")
            run_url = _github_run_url()
            if run_url:
                lines += ["", f"Run: {run_url}"]
            send_email("JavDB login blocked on every proxy", "\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            logger.warning("All-blocked alert email failed (%s) — the run continues", exc)

    def _record_after_login(self, proxy_name: str, verified: bool) -> None:
        """Report one login attempt; only a still-challenged POST carries a reason."""
        reason = None
        if not verified:
            login_ctx = self._login_state()
            last = getattr(login_ctx, 'last_login_failure_reason', None)
            if last == "slot_taken":
                return  # no signin was sent, so nothing to report
            reason = last if last == "cf_challenge" else None
            if last == "get_challenge" and not self._login_proxy_name:
                # A challenged login page: stop using this proxy for the rest
                # of the process, whichever path ran the login.
                login_ctx.login_attempts_per_proxy[proxy_name] = (
                    LOGIN_ATTEMPTS_PER_PROXY_LIMIT
                )
        self._record_login_attempt(
            proxy_name, "success" if verified else "failure", reason=reason,
        )

    def _adopt_if_newer(
        self, directory, task, login_queue: queue_module.Queue, *, release_lease: bool = True,
    ) -> bool:
        """ADR-063 D8: take a cookie a peer published while we waited for the lease.

        A login now would only kick the peer's fresh session.  On adoption the
        lease is released and *task* is sent to the logged-in worker, so the
        caller must treat the task as handled.  Caller holds ``self._lock``.
        """
        if directory is None:
            return False
        version = getattr(directory, "version", None)
        cookie = getattr(directory, "cookie", None)
        proxy = getattr(directory, "proxy_name", None)
        login_ctx = self._login_state()
        local = login_ctx.current_login_state_version or 0
        if type(version) is not int or version <= local or not cookie or not proxy:
            return False
        target = next((w for w in self._all_workers if w.proxy_name == proxy), None)
        if target is None or self._has_exited(target):
            # Published through a proxy outside this pool, or by a worker that has
            # stopped: nobody here would serve the login queue for it.
            return False
        target._handler.config.javdb_session_cookie = cookie
        login_ctx.current_login_state_version = version
        login_ctx.refreshed_session_cookie = cookie
        login_ctx.logged_in_proxy_name = proxy
        self._cooldown_until_ms = 0
        self.logged_in_worker_id = target.worker_id
        if release_lease:
            self._release_login_lease()
        if hasattr(task, "failed_proxies"):
            task.failed_proxies.discard(proxy)
        _set_login_verified(task, True)
        login_queue.put(task)
        logger.info(
            "Adopted the cookie published by [%s] (version %d) instead of logging in",
            proxy, version,
        )
        return True

    def _auto_login_sweep(
        self, exclude: set, task, login_queue: queue_module.Queue,
    ) -> Tuple[Optional[int], bool]:
        """ADR-063 D5-D8: try candidates in order, one lease each.

        Returns ``(worker_id, parked)`` like
        :meth:`_find_and_login_next_worker_with_lease`.  A signin POST still
        challenged after the clearance retry blocks the proxy (recorded before
        the lease is released); a challenge on the login page, a transport
        error or a failed verification just moves on; a captcha or other
        failure retries the same proxy within the per-proxy limit.
        """
        for worker in self._candidate_order(exclude):
            # The order was computed before any login ran: re-check the
            # 3-proxy process limit and the block list for every candidate.
            if not self._may_log_in(worker):
                continue
            login_ctx = self._login_state()
            if self._budget_spent(login_ctx):
                return None, False
            # Measured before the request: the Worker's TTL starts when it grants.
            lease_at = time.monotonic()
            acquired = self._try_acquire_login_lease(worker.proxy_name)
            if acquired is None:
                self._give_up_login_task(task, login_queue, worker.proxy_name)
                return None, True
            if not acquired:
                self._park_login_task_for_unknown_target(
                    task, login_queue, worker.proxy_name,
                )
                return None, True
            try:
                # One lease per candidate: same-proxy retries keep it (ADR-063 D8).
                directory = self._login_directory(refresh=True)
                if self._adopt_if_newer(directory, task, login_queue, release_lease=False):
                    return None, True
                if self._is_login_blocked(worker.proxy_name):
                    continue
                login_ctx.login_failures_per_proxy[worker.proxy_name] = 0
                while True:
                    before = login_ctx.login_attempts_per_proxy.get(worker.proxy_name, 0)
                    verified, _cookie = self._login_and_verify(
                        worker, deadline=lease_at + LOGIN_LEASE_DEADLINE_SEC,
                    )
                    self._record_after_login(worker.proxy_name, verified)
                    if verified:
                        self.logged_in_worker_id = worker.worker_id
                        logger.info(
                            "[%s] Logged in successfully, "
                            "becoming the logged-in worker for login-required pages",
                            worker.proxy_name,
                        )
                        return worker.worker_id, False
                    reason = getattr(login_ctx, 'last_login_failure_reason', None)
                    after = login_ctx.login_attempts_per_proxy.get(worker.proxy_name, 0)
                    if not (
                        reason in ("captcha", "other")
                        and before < after < LOGIN_ATTEMPTS_PER_PROXY_LIMIT
                        and self._may_log_in(worker)
                        and not self._budget_spent(login_ctx)
                        and time.monotonic() < lease_at + LOGIN_LEASE_DEADLINE_SEC
                        # A failure that tripped the cross-runner cooldown ends the
                        # retries; the next acquire runs the existing cooldown exit.
                        and self._cooldown_until_ms <= int(time.time() * 1000)
                    ):
                        break  # a captcha/other failure is the only same-proxy retry
            finally:
                self._release_login_lease()
        # The sweep may just have blocked the last proxy: re-read the Worker's
        # view so the all-blocked alert does not wait for the next login wall.
        self._login_directory(refresh=True)
        self._maybe_alert_all_blocked()
        return None, False

    def _find_and_login_next_worker_with_lease(
        self,
        exclude: set | None,
        task,
        login_queue: queue_module.Queue,
        hint_proxy_name: str,
    ) -> Tuple[Optional[int], bool]:
        """Run :meth:`_find_and_login_next_worker` under the DO lease.

        Returns ``(next_worker_id, parked)``.  ``parked=True`` semantics
        match :meth:`_login_and_verify_with_lease` — caller must
        ``return`` immediately.  ``hint_proxy_name`` is recorded as the
        lease's ``target_proxy_name`` for the initial acquire; when the
        actual login succeeds on a different proxy the lease is released
        and re-acquired with the correct ``target_proxy_name`` before
        publishing.
        """
        # No eligible proxy (e.g. the pinned one is exhausted or gone): nothing
        # would be attempted, so take no lease and record no failure that could
        # push every runner into the P2-C cooldown.
        if not self._candidate_order(exclude or set()):
            # No proxy may log in here (all blocked, or this process used its
            # candidates): a cookie another runner already published is still usable.
            if not self._login_proxy_name and self._adopt_if_newer(
                self._login_directory(refresh=True), task, login_queue,
                release_lease=False,
            ):
                return None, True
            self._maybe_alert_all_blocked()
            return None, False
        if not self._login_proxy_name:
            return self._auto_login_sweep(exclude or set(), task, login_queue)
        lease_at = time.monotonic()  # before the request, as in the sweep
        acquired = self._try_acquire_login_lease(hint_proxy_name)
        if acquired is None:
            self._give_up_login_task(task, login_queue, hint_proxy_name)
            return None, True
        if not acquired:
            self._park_login_task_for_unknown_target(task, login_queue, hint_proxy_name)
            return None, True
        try:
            self._login_state().last_login_failure_reason = None
            next_wid, cookie = self._find_and_login_next_worker(
                exclude=exclude, deadline=lease_at + LOGIN_LEASE_DEADLINE_SEC,
            )
            if next_wid is None:
                # Only the pinned proxy may log in, so it is the one that failed
                # (not the hint).  Record before releasing so a challenged
                # signin blocks it before any peer can try (ADR-063 D8).
                self._record_after_login(self._login_proxy_name, False)
        finally:
            self._release_login_lease()

        if next_wid is not None and cookie:
            success_worker = self._worker_for_id(next_wid)
            actual_proxy = success_worker.proxy_name if success_worker else None
            if actual_proxy:
                self._reacquire_and_publish(actual_proxy, cookie)

        # P2-C: report the aggregate outcome of the multi-proxy sweep so
        # the cross-runner failure budget reflects this attempt.  We
        # attribute it to the proxy that ultimately succeeded
        # (``next_wid``) or to the hint proxy when nothing worked.
        if next_wid is not None:
            success_worker = self._worker_for_id(next_wid)
            if success_worker is None:
                logger.warning(
                    "Login helper returned unknown worker_id=%s; "
                    "skipping success attribution",
                    next_wid,
                )
            else:
                self._record_login_attempt(success_worker.proxy_name, "success")
        return next_wid, False

    def _park_login_task_for_unknown_target(
        self,
        task,
        login_queue: queue_module.Queue,
        hint_proxy_name: str,
    ) -> None:
        """Park *task* even though we don't know which proxy will end up logging in.

        Reuses :meth:`_park_login_task` with the hint proxy name; the
        poller treats ``proxy_name`` as a free-form tag (only used to
        ``failed_proxies.discard`` on the eventual published proxy).
        """
        self._park_login_task(
            types.SimpleNamespace(proxy_name=hint_proxy_name),
            task,
            login_queue,
        )

    @staticmethod
    def _has_exited(worker) -> bool:
        """True for a worker thread that started and has since stopped (e.g. task cap)."""
        started = getattr(worker, "_started", None)
        return bool(started is not None and started.is_set() and not worker.is_alive())

    def _login_candidates(self, exclude: set):
        """Workers a pool sweep may log in through, in pool order."""
        login_ctx = self._login_state()
        return [
            w for w in self._all_workers
            if w.proxy_name not in exclude
            and self._may_log_in(w)
            and not self._has_exited(w)
            and login_ctx.login_attempts_per_proxy.get(w.proxy_name, 0)
            < LOGIN_ATTEMPTS_PER_PROXY_LIMIT
        ]

    @staticmethod
    def _budget_spent(login_ctx) -> bool:
        return (
            login_ctx.login_total_budget > 0
            and login_ctx.login_total_attempts >= login_ctx.login_total_budget
        )

    def _may_log_in(self, worker) -> bool:
        """With LOGIN_PROXY_NAME set, only that proxy may log in (BFR-053).

        Sweeping the pool after a failed login spreads Cloudflare's penalty
        on the signin POST to every proxy IP.  With it empty (ADR-063), a
        proxy the Worker marks login-blocked may not log in, and at most
        :data:`LOGIN_PROXY_CANDIDATE_LIMIT` distinct proxies may try per
        process.
        """
        if self._login_proxy_name:
            return worker.proxy_name == self._login_proxy_name
        if self._is_login_blocked(worker.proxy_name):
            return False
        tried = PROCESS_LOGIN_LEDGER.candidates_tried
        return worker.proxy_name in tried or len(tried) < LOGIN_PROXY_CANDIDATE_LIMIT

    def _login_directory(self, *, refresh: bool = False):
        """The Worker's ``GET /login_state`` view, or ``None`` (fail-open, D10).

        Cached for one login decision; ``refresh=True`` re-reads it.
        """
        if self._directory_loaded and not refresh:
            return self._directory
        directory = None
        client = self._login_state_client()
        if client is not None:
            try:
                directory = client.get_state()
            except LoginStateUnavailable as exc:
                logger.warning(
                    "DO get_state failed (%s) — selecting login proxy without "
                    "block information (fail-open)", exc,
                )
        self._directory = directory
        self._directory_loaded = True
        return directory

    def _is_login_blocked(self, proxy_name: str) -> bool:
        directory = self._login_directory()
        if directory is None:
            return False
        # int() coercion: tests hand in duck-typed clients; a non-numeric
        # reply must read as "not blocked", never break a login.
        try:
            blocked_until = int(directory.login_blocked.get(proxy_name, 0))
            now_ms = int(directory.server_time_ms) or int(time.time() * 1000)
        except (AttributeError, TypeError, ValueError):
            return False
        return blocked_until > now_ms

    def _candidate_order(self, exclude: set) -> list:
        """Eligible login workers in ADR-063 D6 order.

        ``last_success_proxy`` first, then the rest by health score
        (descending, unknown last) when the selection signal is configured,
        otherwise in pool order.  With ``LOGIN_PROXY_NAME`` set this is just
        the pinned worker.
        """
        candidates = self._login_candidates(exclude)
        if self._login_proxy_name:
            return candidates
        signal = getattr(self._services(), "proxy_selection_signal", None)
        if signal is not None:
            def score(w):
                try:
                    value = signal.score_for(w.proxy_name)
                except Exception:  # noqa: BLE001 — a scoring hiccup must not block a login
                    value = None
                return -1.0 if value is None else float(value)
            candidates = sorted(candidates, key=score, reverse=True)
        directory = self._login_directory()
        last = getattr(directory, "last_success_proxy", None)
        if isinstance(last, str) and last:
            candidates = (
                [w for w in candidates if w.proxy_name == last]
                + [w for w in candidates if w.proxy_name != last]
            )
        return candidates

    # -- public API --------------------------------------------------------

    def is_login_worker(self, worker_proxy_name: str, worker_id: int) -> bool:
        """Check if *worker_id* should prioritise the login queue.

        Must be called while holding :attr:`lock`.
        """
        return use_login_queue_priority(
            self._login_proxy_name, worker_proxy_name,
            self.logged_in_worker_id, worker_id,
        )

    def has_login_owner(self) -> bool:
        """True when some worker is guaranteed to drain ``login_queue``.

        Answered by asking :func:`use_login_queue_priority` — the very
        predicate the workers use — about every worker in the pool, so it
        cannot disagree with :meth:`is_login_worker`.  A bare
        ``logged_in_worker_id is not None or bool(self._login_proxy_name)``
        would: ``ParallelFetchBackend.start()`` filters pre-banned proxies
        out of the pool but still passes ``LOGIN_PROXY_NAME`` in, so a
        configured-but-absent login proxy would claim ownership that no
        live worker honours, and ``login_queue`` would stall forever.

        When this is ``False`` nothing matches, so tasks already sitting in
        ``login_queue`` would starve until the next login wall designates an
        owner.  Callers use it to keep the queue drained (workers) and to
        decide whether login-only routing is safe (index submission).

        Call while holding :attr:`lock` when the answer must be consistent
        with a decision made under it (the worker path does).  The lock-free
        read is a plain scan and is safe as an advisory hint.
        """
        return any(
            use_login_queue_priority(
                self._login_proxy_name, worker.proxy_name,
                self.logged_in_worker_id, worker.worker_id,
            )
            for worker in self._all_workers
            if not self._has_exited(worker)
        )

    def handle_login_required(
        self,
        worker,
        task,
        video_code: str,
        login_queue: queue_module.Queue,
        task_queue: queue_module.Queue,
    ) -> None:
        """Full login state machine: re-login / switch / budget / requeue.

        This is a 1-to-1 extraction of ``ProxyWorker._handle_login_required``
        from ``scripts.spider.detail.parallel_mode``.  All branch logic, counters, and log
        messages are identical — the only difference is that ``worker``,
        ``task``, and ``queue`` references are parameterised so the same code
        works for spider, backfill, and alignment workers.
        """
        with self._lock:
            self._directory_loaded = False
            login_ctx = self._login_state()
            # -- Route to existing logged-in worker (not self) -------------
            if (
                self.logged_in_worker_id is not None
                and self.logged_in_worker_id != worker.worker_id
            ):
                # ``worker_id`` is not guaranteed to be a 0-based index into
                # ``_all_workers`` (legacy callers may pass non-sequential ids),
                # so look it up via the existing helper instead of treating the
                # id as a list index.
                logged_in_worker = self._worker_for_id(self.logged_in_worker_id)
                if logged_in_worker is None:
                    logger.warning(
                        "logged_in_worker_id=%s not present in _all_workers; "
                        "treating as unset and falling through to login flow",
                        self.logged_in_worker_id,
                    )
                    self.logged_in_worker_id = None
                elif (
                    getattr(task, "login_exhausted", False)
                    and self._cooldown_until_ms > int(time.time() * 1000)
                ):
                    # P2-C give-up during a cooldown: routing back to the
                    # logged-in worker would undo its failed_proxies entry and
                    # bounce the task between queues until the cooldown ends.
                    task.failed_proxies.add(worker.proxy_name)
                    requeue_front(task_queue, task)
                    return
                else:
                    logged_in_proxy = logged_in_worker.proxy_name
                    task.failed_proxies.discard(logged_in_proxy)
                    login_queue.put(task)
                    logger.info(
                        "%s Login required for %s, "
                        "routing to logged-in worker [%s]",
                        _task_worker_ctx(task.entry_index, worker.proxy_name),
                        video_code, logged_in_proxy,
                    )
                    return

            # -- Budget exhausted ------------------------------------------
            if (
                login_ctx.login_total_budget > 0
                and login_ctx.login_total_attempts >= login_ctx.login_total_budget
            ):
                logger.warning(
                    "%s Login budget exhausted (%d/%d), "
                    "treating %s as normal failure",
                    _task_worker_ctx(task.entry_index, worker.proxy_name),
                    login_ctx.login_total_attempts, login_ctx.login_total_budget,
                    video_code,
                )
                self.logged_in_worker_id = None
                login_ctx.refreshed_session_cookie = None
                login_ctx.logged_in_proxy_name = None
                task.login_exhausted = True
                task.failed_proxies.add(worker.proxy_name)
                requeue_front(task_queue, task)
                return

            # -- Self is the logged-in worker but session went stale -------
            if self.logged_in_worker_id == worker.worker_id:
                # If this task was already requeued after a verified login,
                # the session has been proven valid against fixed pages —
                # so a fresh login wall on this URL is *not* a session
                # problem.  Treat it as a normal page/proxy failure and let
                # another proxy try, instead of burning more login budget.
                if _get_login_verified(task):
                    logger.info(
                        "%s Login wall on %s after a verified login refresh "
                        "— treating as page/proxy failure (no extra login attempt)",
                        _task_worker_ctx(task.entry_index, worker.proxy_name),
                        video_code,
                    )
                    # Release login ownership so that if the cookie is
                    # actually invalid (e.g. quickly revoked after
                    # verification), other workers that hit LoginRequired
                    # will no longer delegate back to this worker via
                    # ``login_queue`` — otherwise the task could ping-pong
                    # between workers without ever triggering another login
                    # attempt.  The next login wall will go through the
                    # "no logged-in worker yet" branch and can pick a fresh
                    # proxy for re-login.
                    self.logged_in_worker_id = None
                    login_ctx.refreshed_session_cookie = None
                    login_ctx.logged_in_proxy_name = None
                    task.failed_proxies.add(worker.proxy_name)
                    requeue_front(task_queue, task)
                    return

                self.unshared_cookies.add(worker._handler.config.javdb_session_cookie)
                # Inform the cross-runtime DO that the published cookie is
                # bad before we attempt to publish a replacement; the
                # optimistic version lock prevents us from clobbering a
                # newer cookie a peer may have just published while we
                # were spinning up.
                self._invalidate_do_state_if_owned()

                stale_count = (
                    login_ctx.login_failures_per_proxy.get(worker.proxy_name, 0) + 1
                )
                login_ctx.login_failures_per_proxy[worker.proxy_name] = stale_count
                proxy_attempts = login_ctx.login_attempts_per_proxy.get(
                    worker.proxy_name, 0,
                )

                need_switch = (
                    stale_count >= LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH
                    or proxy_attempts >= LOGIN_ATTEMPTS_PER_PROXY_LIMIT
                    or not self._may_log_in(worker)
                )

                if not need_switch:
                    logger.info(
                        "%s Session stale for %s, attempting re-login "
                        "(stale: %d/%d, logins: %d/%d)",
                        _task_worker_ctx(task.entry_index, worker.proxy_name),
                        video_code,
                        stale_count, LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH,
                        proxy_attempts, LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
                    )
                    verified, _, parked = self._login_and_verify_with_lease(
                        worker, task, login_queue,
                    )
                    if parked:
                        return
                    if verified:
                        self.logged_in_worker_id = worker.worker_id
                        _set_login_verified(task, True)
                        login_queue.put(task)
                        return
                    logger.warning(
                        "[%s] Re-login failed (or fixed-page verification failed), "
                        "switching proxy",
                        worker.proxy_name,
                    )
                else:
                    logger.info(
                        "%s Proxy reached switch threshold for %s "
                        "(stale: %d, logins: %d), switching to next proxy",
                        _task_worker_ctx(task.entry_index, worker.proxy_name),
                        video_code,
                        stale_count, proxy_attempts,
                    )

                # Try to switch to another proxy
                self.logged_in_worker_id = None
                login_ctx.refreshed_session_cookie = None
                login_ctx.logged_in_proxy_name = None

                next_wid, parked = self._find_and_login_next_worker_with_lease(
                    exclude={worker.proxy_name},
                    task=task,
                    login_queue=login_queue,
                    hint_proxy_name=worker.proxy_name,
                )
                if parked:
                    return
                if next_wid is not None:
                    next_worker = self._worker_for_id(next_wid)
                    if next_worker is not None:
                        task.failed_proxies.discard(next_worker.proxy_name)
                    else:
                        logger.warning(
                            "Login helper returned unknown worker_id=%s",
                            next_wid,
                        )
                    _set_login_verified(task, True)
                    login_queue.put(task)
                    return

                # No other proxy — give current proxy another round if budget
                # remains.
                cur_attempts = login_ctx.login_attempts_per_proxy.get(
                    worker.proxy_name, 0,
                )
                if cur_attempts < LOGIN_ATTEMPTS_PER_PROXY_LIMIT and self._may_log_in(worker):
                    login_ctx.login_failures_per_proxy[worker.proxy_name] = 0
                    verified, _, parked = self._login_and_verify_with_lease(
                        worker, task, login_queue,
                    )
                    if parked:
                        return
                    if verified:
                        self.logged_in_worker_id = worker.worker_id
                        _set_login_verified(task, True)
                        login_queue.put(task)
                        return

                # Exhausted — normal proxy failure path
                task.login_exhausted = True
                task.failed_proxies.add(worker.proxy_name)
                requeue_front(task_queue, task)
                return

            # -- No logged-in worker yet — try to become one ---------------

            # Honour LOGIN_PROXY_NAME delegation if that proxy still viable
            # Skipped during a P2-C cooldown: give-ups never raise the LP's
            # attempt count, so delegating would bounce the task forever.
            if (
                self._login_proxy_name
                and worker.proxy_name != self._login_proxy_name
                and self._cooldown_until_ms <= int(time.time() * 1000)
                and any(
                    w.proxy_name == self._login_proxy_name and not self._has_exited(w)
                    for w in self._all_workers
                )
            ):
                lp_attempts = login_ctx.login_attempts_per_proxy.get(
                    self._login_proxy_name, 0,
                )
                if lp_attempts < LOGIN_ATTEMPTS_PER_PROXY_LIMIT:
                    task.failed_proxies.discard(self._login_proxy_name)
                    login_queue.put(task)
                    logger.info(
                        "%s Login required for %s, "
                        "routing to LOGIN_PROXY_NAME worker [%s]",
                        _task_worker_ctx(task.entry_index, worker.proxy_name),
                        video_code, self._login_proxy_name,
                    )
                    return

            # Try login on own proxy
            own_attempts = login_ctx.login_attempts_per_proxy.get(
                worker.proxy_name, 0,
            )
            # ADR-063 D6: in auto mode there is no separate own-proxy login: the
            # sweep starts from the remembered proxy, tries the proxy that hit the
            # wall when it comes up, and applies one set of failure rules
            # (move on, or retry the same proxy for a captcha) to every candidate.
            if self._login_proxy_name:
                if (
                    own_attempts < LOGIN_ATTEMPTS_PER_PROXY_LIMIT
                    and self._may_log_in(worker)
                ):
                    verified, _, parked = self._login_and_verify_with_lease(
                        worker, task, login_queue,
                    )
                    if parked:
                        return
                    if verified:
                        self.logged_in_worker_id = worker.worker_id
                        logger.info(
                            "[%s] Logged in successfully, "
                            "becoming the logged-in worker for login-required pages",
                            worker.proxy_name,
                        )
                        _set_login_verified(task, True)
                        login_queue.put(task)
                        return

            # Try every other proxy (auto mode: every candidate, own proxy included)
            next_wid, parked = self._find_and_login_next_worker_with_lease(
                exclude={worker.proxy_name} if self._login_proxy_name else set(),
                task=task,
                login_queue=login_queue,
                hint_proxy_name=worker.proxy_name,
            )
            if parked:
                return
            if next_wid is not None:
                next_worker = self._worker_for_id(next_wid)
                if next_worker is not None:
                    task.failed_proxies.discard(next_worker.proxy_name)
                else:
                    logger.warning(
                        "Login helper returned unknown worker_id=%s",
                        next_wid,
                    )
                _set_login_verified(task, True)
                login_queue.put(task)
                return

            # Nothing worked — normal proxy failure path
            logger.warning(
                "%s Login required for %s but no proxy available, "
                "treating as normal failure",
                _task_worker_ctx(task.entry_index, worker.proxy_name),
                video_code,
            )
            task.login_exhausted = True
            task.failed_proxies.add(worker.proxy_name)
            requeue_front(task_queue, task)
