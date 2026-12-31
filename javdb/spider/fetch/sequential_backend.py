"""Sequential detail backend that adapts fallback fetches to EngineResult."""

from __future__ import annotations

import queue as queue_module
from typing import Optional

from javdb.infra.logging import get_logger

from javdb.spider.fetch.backend import FetchBackend, FetchRuntimeState
from javdb.spider.fetch.fallback import fetch_detail_page_with_fallback
from javdb.spider.fetch.fetch_engine import EngineResult, EngineTask
from javdb.spider.runtime.sleep import ensure_sleep_runtime, movie_sleep_mgr
from javdb.parsing.magnet_categorize import categorize

logger = get_logger(__name__)


class SequentialFetchBackend(FetchBackend):
    """Single-worker detail backend built on fetch_detail_page_with_fallback."""

    def __init__(
        self,
        session,
        *,
        runtime=None,
        use_proxy: bool,
        use_cf_bypass: bool,
        use_cookie: bool,
        is_adhoc_mode: bool,
    ):
        self._runtime = runtime
        self._session = session
        self._use_cookie = use_cookie
        self._is_adhoc_mode = is_adhoc_mode
        self._task_queue: queue_module.Queue[EngineTask] = queue_module.Queue()
        self._started = False
        self._done = False
        # The first page waits too: a bulk job opens a new backend for each batch.
        self._pending_movie_sleep = True
        self._runtime_state = FetchRuntimeState(
            use_proxy=use_proxy,
            use_cf_bypass=use_cf_bypass,
        )

    @property
    def worker_count(self) -> int:
        return 1

    def _sleep_manager(self):
        if self._runtime is not None:
            return ensure_sleep_runtime(self._runtime).movie_sleep_mgr
        return movie_sleep_mgr

    def start(self) -> None:
        self._started = True

    def submit_task(self, task: EngineTask) -> None:
        if self._done:
            raise RuntimeError("Cannot submit after mark_done()")
        self._task_queue.put(task)

    def mark_done(self) -> None:
        self._done = True

    def runtime_state(self) -> FetchRuntimeState:
        return FetchRuntimeState(
            use_proxy=self._runtime_state.use_proxy,
            use_cf_bypass=self._runtime_state.use_cf_bypass,
        )

    def results(self):
        if not self._started:
            self.start()

        while True:
            try:
                task = self._task_queue.get_nowait()
            except queue_module.Empty:
                return

            if self._pending_movie_sleep:
                self._sleep_manager().sleep()
                self._pending_movie_sleep = False

            yield self._process_task(task)

    def shutdown(self, *, timeout: float = 10) -> list[EngineTask]:
        del timeout

        self._done = True
        orphaned: list[EngineTask] = []
        while True:
            try:
                orphaned.append(self._task_queue.get_nowait())
            except queue_module.Empty:
                break
        return orphaned

    def _process_task(self, task: EngineTask) -> EngineResult:
        (
            magnets,
            actor_info,
            actor_gender,
            actor_link,
            supporting_actors,
            parse_success,
            movie_detail,
            effective_use_proxy,
            effective_use_cf_bypass,
        ) = fetch_detail_page_with_fallback(
            task.url,
            self._session,
            use_cookie=self._use_cookie,
            use_proxy=self._runtime_state.use_proxy,
            use_cf_bypass=self._runtime_state.use_cf_bypass,
            entry_index=task.entry_index,
            is_adhoc_mode=self._is_adhoc_mode,
            runtime=self._runtime,
        )

        if parse_success:
            self._runtime_state = FetchRuntimeState(
                use_proxy=effective_use_proxy,
                use_cf_bypass=effective_use_cf_bypass,
            )
            return EngineResult(
                task=task,
                success=True,
                data={
                    "magnet_links": categorize(magnets, task.entry_index),
                    "actor_info": actor_info or "",
                    "actor_gender": actor_gender or "",
                    "actor_link": actor_link or "",
                    "supporting": supporting_actors or "",
                    "movie_detail": movie_detail,
                },
                used_cf=effective_use_cf_bypass,
                worker_name="sequential",
                _ack_callback=self._acknowledge_result,
            )

        return EngineResult(
            task=task,
            success=False,
            used_cf=effective_use_cf_bypass,
            error="fetch_failed",
            worker_name="sequential",
            _ack_callback=self._acknowledge_result,
        )

    def _acknowledge_result(
        self,
        outcome_status: str,
        runtime_state_changed: bool,
    ) -> None:
        if outcome_status in {"failed", "skipped"}:
            self._pending_movie_sleep = True
            return

        if outcome_status == "no_row":
            return

        if runtime_state_changed:
            self._sleep_manager().sleep()
            self._pending_movie_sleep = False
            return

        self._pending_movie_sleep = True
