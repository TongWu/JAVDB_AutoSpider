"""A run whose detail pages yield zero magnets fails loudly (BFR-051, BFR-052 #6/#8)."""
from __future__ import annotations

import itertools
from types import SimpleNamespace

import javdb.spider.detail.runner as runner
import javdb.spider.runtime.state as state
from javdb.spider.app import run_service
from javdb.spider.detail.runner import DetailPersistOutcome, process_detail_entries
from javdb.spider.fetch.backend import FetchRuntimeState
from javdb.spider.fetch.fetch_engine import EngineResult
from javdb.spider.services.content_filter import FilterDecision, Rule


class _Backend:
    """Yields one parsed result per entry; magnets decided by `with_magnets`."""

    def __init__(self, with_magnets, *, success=True, tags=()):
        self.with_magnets = with_magnets
        self.success = success
        self.tags = list(tags)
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
            detail = SimpleNamespace(magnets=[object()] if has else [], actors=[], tags=self.tags, video_code="M")
            yield EngineResult(
                task=task, success=self.success,
                data={"magnet_links": {}, "actor_info": "", "actor_gender": "",
                      "actor_link": "", "supporting": "", "movie_detail": detail},
                _ack_callback=lambda *_a: None,
            )

    def shutdown(self, *, timeout=10):
        return []


_RUN_NO = itertools.count()


def _run(monkeypatch, with_magnets, backend=None, **kwargs):
    monkeypatch.setattr(state, "global_movie_claim_client", None, raising=False)
    monkeypatch.setattr(state, "global_work_distributor_client", None, raising=False)
    monkeypatch.setattr(runner, "persist_parsed_detail_result",
                        lambda **_k: DetailPersistOutcome(status="no_row", no_new_torrents=1))
    # Unique hrefs per call: the runner skips hrefs already parsed this process.
    run_no = next(_RUN_NO)
    entries = [{"href": f"/v/r{run_no}m{i}", "video_code": f"M-{i}", "page": 1, "title": "t"}
               for i in range(len(with_magnets))]
    return process_detail_entries(
        backend=backend or _Backend(with_magnets), entries=entries, phase=1, history_data={},
        history_file="h.csv", csv_path="r.csv", fieldnames=["href"], dry_run=True,
        use_history_for_saving=False, is_adhoc_mode=False, **kwargs,
    )


def test_counts_parsed_details_and_those_with_magnets(monkeypatch):
    res = _run(monkeypatch, [True, False, False])
    assert (res["details_parsed"], res["details_with_magnets"]) == (3, 1)


def test_failed_detail_fetches_are_counted_as_failed_not_parsed(monkeypatch):
    res = _run(monkeypatch, [False] * 3, backend=_Backend([False] * 3, success=False))
    assert (res["failed"], res["details_parsed"], res["details_with_magnets"]) == (3, 0, 0)


_TAG_INCLUDE = [Rule(id=1, dimension="tag", mode="include", value="Drama", enabled=True)]


def test_content_filtered_details_count_as_parsed(monkeypatch):
    monkeypatch.setattr(runner, "evaluate",
                        lambda *_a: FilterDecision(keep=False, reasons=["x"]))
    res = _run(monkeypatch, [True, False, False], content_filter_rules=_TAG_INCLUDE)
    assert (res["details_parsed"], res["details_with_magnets"]) == (3, 1)


def test_counts_pages_missing_content_filter_data(monkeypatch):
    # No tags parsed: the tag include rule fails open and the page is flagged.
    res = _run(monkeypatch, [True, True], content_filter_rules=_TAG_INCLUDE)
    assert (res["details_parsed"], res["details_filter_data_missing"]) == (2, 2)

    drama = SimpleNamespace(name="Drama", href="/tags/drama")
    res = _run(monkeypatch, [True, True], backend=_Backend([True, True], tags=[drama]),
               content_filter_rules=_TAG_INCLUDE)
    assert res["details_filter_data_missing"] == 0


def _health(parsed=0, failed=0, with_magnets=0, filter_data_missing=0):
    return run_service._detail_health_failure(
        parsed=parsed, failed=failed, with_magnets=with_magnets,
        filter_data_missing=filter_data_missing,
    )


def test_detail_health_zero_magnet_threshold():
    n = run_service.ZERO_MAGNET_ALERT_MIN_DETAILS
    assert _health(parsed=n) == "zero_magnets_extracted"
    assert _health(parsed=n - 1) is None                 # too few pages to judge
    assert _health(parsed=n, with_magnets=1) is None     # one page with magnets is enough


def test_detail_health_counts_failed_pages_as_attempted():
    n = run_service.ZERO_MAGNET_ALERT_MIN_DETAILS
    assert _health(failed=n) == "detail_fetch_failed"            # total outage
    assert _health(parsed=3, failed=n - 3) == "zero_magnets_extracted"
    assert _health(failed=n - 1) is None
    assert _health(parsed=1, failed=50, with_magnets=1) is None  # partial failure stays green
    assert _health() is None                                     # quiet day


def test_detail_health_fails_when_every_parsed_page_lacked_filter_data():
    n = run_service.ZERO_MAGNET_ALERT_MIN_DETAILS
    assert _health(parsed=n, with_magnets=n, filter_data_missing=n) == "content_filter_data_missing"
    assert _health(parsed=n, with_magnets=n, filter_data_missing=n - 1) is None
    assert _health(parsed=n - 1, with_magnets=1, filter_data_missing=n - 1) is None
    # Strict rule dropping on real data: nothing is missing, stays green.
    assert _health(parsed=n, with_magnets=n, filter_data_missing=0) is None
