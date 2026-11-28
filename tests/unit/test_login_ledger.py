"""ADR-063 D7: login attempt counters outlive a runtime within one process."""

from __future__ import annotations

from javdb.spider.runtime.context import LoginRunState
from javdb.spider.runtime.login_ledger import PROCESS_LOGIN_LEDGER


def test_two_runtimes_share_attempt_counts():
    first = LoginRunState()
    first.login_attempts_per_proxy["P1"] = 2
    first.login_total_attempts += 1
    second = LoginRunState()  # a backfill chunk builds a fresh runtime
    assert second.login_attempts_per_proxy["P1"] == 2
    assert second.login_total_attempts == 1


def test_total_attempts_setter_writes_through():
    LoginRunState().login_total_attempts = 5
    assert PROCESS_LOGIN_LEDGER.total_attempts == 5


def test_candidates_tried_is_process_wide():
    PROCESS_LOGIN_LEDGER.candidates_tried.add("P1")
    assert "P1" in PROCESS_LOGIN_LEDGER.candidates_tried


def test_reset_clears_everything():
    LoginRunState().login_attempts_per_proxy["P1"] = 1
    PROCESS_LOGIN_LEDGER.total_attempts = 3
    PROCESS_LOGIN_LEDGER.candidates_tried.add("P1")
    PROCESS_LOGIN_LEDGER.reset()
    assert PROCESS_LOGIN_LEDGER.attempts_per_proxy == {}
    assert PROCESS_LOGIN_LEDGER.total_attempts == 0
    assert PROCESS_LOGIN_LEDGER.candidates_tried == set()
    assert LoginRunState().login_attempts_per_proxy == {}


def test_reset_keeps_the_same_dict_objects_so_existing_runtimes_see_it():
    ctx = LoginRunState()
    ctx.login_attempts_per_proxy["P1"] = 1
    PROCESS_LOGIN_LEDGER.reset()
    assert ctx.login_attempts_per_proxy == {}


def test_try_reserve_is_atomic_and_bounded():
    import threading

    from javdb.spider.runtime.login_ledger import PROCESS_LOGIN_LEDGER as L

    results = []

    def reserve(name):
        results.append(L.try_reserve(name, 3))

    threads = [threading.Thread(target=reserve, args=(f"P{i}",)) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(results) == 3 and len(L.candidates_tried) == 3
    assert L.try_reserve(next(iter(L.candidates_tried)), 3) is True  # already reserved
    assert L.try_reserve("brand-new", None) is True  # no limit (pinned mode)
