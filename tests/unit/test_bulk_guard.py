"""ADR-067 D3, D5, D6: when a bulk job must pause or stop."""
from datetime import datetime

import pytest

from javdb.proxy import ban_manager
from javdb.spider.runtime import bulk
from javdb.spider.runtime.bulk import SGT, BulkGuard, BulkStop
from javdb.spider.runtime.sleep import MovieSleepManager, proxy_record

NOON = datetime(2026, 12, 25, 12, 0, tzinfo=SGT)


@pytest.fixture(autouse=True)
def _no_earlier_bans(monkeypatch):
    monkeypatch.setattr(bulk, "install_rust_ban_dispatch", lambda: None)
    ban_manager.local_bans.clear()
    yield
    ban_manager.local_bans.clear()


def _pool(*names):
    for name in names:
        proxy_record(name).requests = 1


@pytest.mark.parametrize("hour,minute,stops", [
    (19, 39, False), (19, 40, True), (22, 29, True), (22, 30, False),
])
def test_quiet_window(hour, minute, stops):
    guard = BulkGuard()
    now = NOON.replace(hour=hour, minute=minute)
    if stops:
        with pytest.raises(BulkStop, match="19:40 to 22:30"):
            guard.check(now)
    else:
        assert guard.check(now) == 0


def test_quiet_window_is_singapore_time_on_any_machine():
    from datetime import timezone

    with pytest.raises(BulkStop):
        BulkGuard().check(datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc))


def test_budget_covers_the_earlier_processes_of_the_job():
    MovieSleepManager(1, 2, proxy_label="a").plan_sleep()
    guard = BulkGuard(requests_so_far=2398)
    assert guard.requests_per_proxy() == 2399
    assert guard.check(NOON) == 0
    MovieSleepManager(1, 2, proxy_label="a").plan_sleep()  # e.g. the next engine
    with pytest.raises(BulkStop, match="2400 requests"):
        guard.check(NOON)


def test_only_a_ban_this_job_caused_stops_it():
    ban_manager._dispatch_remote_ban("before", "ban page")
    guard = BulkGuard()
    ban_manager._dispatch_remote_ban("a", ban_manager.REMOTE_BAN_MIRROR_REASON)
    assert guard.check(NOON) == 0
    ban_manager._dispatch_remote_ban("a", "ban page")
    with pytest.raises(BulkStop, match="banned: a"):
        guard.check(NOON)


def test_two_signals_pause_once_then_stop(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(bulk.time, "monotonic", lambda: clock[0])
    _pool("a", "b", "c", "d", "e")
    guard = BulkGuard()
    proxy_record("a").penalty.record_event()
    assert guard.check(NOON) == 0
    proxy_record("b").penalty.record_event()
    assert guard.check(NOON) == 1800
    clock[0] += 600
    assert guard.check(NOON) == 1200  # still paused, not a second offence
    clock[0] += 1200
    assert guard.check(NOON) == 0
    proxy_record("c").penalty.record_event()
    proxy_record("d").penalty.record_event()
    with pytest.raises(BulkStop, match="2 proxies"):
        guard.check(NOON)


@pytest.mark.parametrize("minute,stops", [(9, False), (10, True)])
def test_a_pause_that_would_end_in_the_quiet_window_is_a_stop(minute, stops):
    # The workers wake up on their own, before anyone asks the guard again.
    _pool("a", "b", "c", "d", "e")
    proxy_record("a").penalty.record_event()
    proxy_record("b").penalty.record_event()
    now = NOON.replace(hour=19, minute=minute)
    if stops:
        with pytest.raises(BulkStop, match="19:40 to 22:30"):
            BulkGuard().check(now)
    else:
        assert BulkGuard().check(now) == 1800


def test_most_of_the_pool_at_once_stops_without_a_pause():
    _pool("a", "b", "c")
    proxy_record("a").penalty.record_event()
    proxy_record("b").penalty.record_event()
    with pytest.raises(BulkStop, match="2 proxies"):
        BulkGuard().check(NOON)


def test_every_page_counts_when_a_sequential_backend_serves_one_page_per_batch(monkeypatch):
    """The quality backfill opens a new backend for each batch (Codex, PR #375)."""
    from javdb.spider.fetch import sequential_backend as sb
    from javdb.spider.fetch.fetch_engine import EngineTask
    from javdb.spider.runtime import sleep
    from javdb.spider.runtime.context import SpiderRuntime

    waits = []
    monkeypatch.setattr(sleep.time, "sleep", waits.append)
    monkeypatch.setattr(sb, "fetch_detail_page_with_fallback",
                        lambda *_a, **_k: ([], "", "", "", "", True, object(), True, False))
    guard = BulkGuard()
    for _batch in range(3):
        backend = sb.SequentialFetchBackend(
            object(), runtime=SpiderRuntime(), use_proxy=True, use_cf_bypass=False,
            use_cookie=False, is_adhoc_mode=False,
        )
        backend.submit_task(EngineTask(url="https://javdb.com/v/a", entry_index="1/1"))
        backend.mark_done()
        for result in backend.results():
            result.acknowledge("reported")
    assert guard.requests_per_proxy() == 3
    assert len(waits) == 3  # and no two pages without a wait between them


def test_sequential_requests_and_push_back_land_on_the_same_proxy():
    """The sequential manager walks the pool, so it counts for the current proxy."""
    from types import SimpleNamespace

    from javdb.spider.runtime.context import SpiderRuntime
    from javdb.spider.runtime.sleep import ensure_sleep_runtime

    current = ["a"]
    runtime = SpiderRuntime()
    runtime.services.proxy_pool = SimpleNamespace(get_current_proxy_name=lambda: current[0])
    manager = ensure_sleep_runtime(runtime).movie_sleep_mgr
    guard = BulkGuard()
    for current[0] in ("a", "a", "b", "c"):
        manager.plan_sleep()
    assert guard.requests_per_proxy() == 2
    for current[0] in ("a", "b"):
        runtime.sleep.penalty_tracker.record_event()
    with pytest.raises(BulkStop, match="2 proxies"):
        guard.check(NOON)
