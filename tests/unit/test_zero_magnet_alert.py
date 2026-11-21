"""A run whose detail pages all yield zero magnets fails loudly (BFR-051)."""
from __future__ import annotations

from types import SimpleNamespace

import javdb.spider.detail.runner as runner
import javdb.spider.runtime.state as state
from javdb.spider.app import run_service
from javdb.spider.detail.runner import DetailPersistOutcome, process_detail_entries
from javdb.spider.fetch.backend import FetchRuntimeState
from javdb.spider.fetch.fetch_engine import EngineResult


class _Backend:
    """Yields one parsed result per entry; magnets decided by `with_magnets`."""

    def __init__(self, with_magnets):
        self.with_magnets = with_magnets
        self.tasks = []

    worker_count = 1

    def start(self):
        return None

    def submit_task(self, task):
        self.tasks.append(task)

    def mark_done(self):
        return None

    def runtime_state(self):
        return FetchRuntimeState(use_proxy=False, use_cf_bypass=False)

    def results(self):
        for task, has in zip(self.tasks, self.with_magnets):
            detail = SimpleNamespace(magnets=[object()] if has else [], actors=[], tags=[], video_code="M")
            yield EngineResult(
                task=task, success=True,
                data={"magnet_links": {}, "actor_info": "", "actor_gender": "",
                      "actor_link": "", "supporting": "", "movie_detail": detail},
                _ack_callback=lambda *_a: None,
            )

    def shutdown(self, *, timeout=10):
        return []


def _run(monkeypatch, with_magnets):
    monkeypatch.setattr(state, "global_movie_claim_client", None, raising=False)
    monkeypatch.setattr(state, "global_work_distributor_client", None, raising=False)
    monkeypatch.setattr(runner, "persist_parsed_detail_result",
                        lambda **_k: DetailPersistOutcome(status="no_row", no_new_torrents=1))
    entries = [{"href": f"/v/m{i}", "video_code": f"M-{i}", "page": 1, "title": "t"}
               for i in range(len(with_magnets))]
    return process_detail_entries(
        backend=_Backend(with_magnets), entries=entries, phase=1, history_data={},
        history_file="h.csv", csv_path="r.csv", fieldnames=["href"], dry_run=True,
        use_history_for_saving=False, is_adhoc_mode=False,
    )


def test_counts_parsed_details_and_those_with_magnets(monkeypatch):
    res = _run(monkeypatch, [True, False, False])
    assert (res["details_parsed"], res["details_with_magnets"]) == (3, 1)


def test_zero_magnet_run_threshold():
    n = run_service.ZERO_MAGNET_ALERT_MIN_DETAILS
    assert run_service._is_zero_magnet_run(n, 0)
    assert not run_service._is_zero_magnet_run(n - 1, 0)   # too few pages to judge
    assert not run_service._is_zero_magnet_run(n, 1)       # one page with magnets is enough
