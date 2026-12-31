"""Unit tests for javdb/spider/runtime/sleep.py: pace, penalty, micro-break, throttle."""

import os
import sys
import time
import threading

import pytest

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, project_root)

from javdb.spider.runtime.sleep import (
    MovieSleepManager,
    PenaltyTracker,
    DualWindowThrottle,
    TripleWindowThrottle,
    COMPOSITE_MULTIPLIER_CAP,
    ABSOLUTE_MAX_SLEEP,
    COOLDOWN_MAX,
    THROTTLE_MAX_WAIT,
    MICRO_BREAK_PROB,
    MICRO_BREAK_EXTRA_MIN,
    MICRO_BREAK_FLOOR,
    MICRO_BREAK_MAX_MOVIES,
    _BASE_MIN,
    _BASE_MAX,
)


# ---------------------------------------------------------------------------
# PenaltyTracker — exact tier values and thread safety
# ---------------------------------------------------------------------------


class TestPenaltyTracker:

    def test_no_events_returns_1(self):
        pt = PenaltyTracker()
        assert pt.get_penalty_factor() == 1.0

    def test_single_event(self):
        pt = PenaltyTracker()
        pt.record_event()
        assert pt.get_penalty_factor() == 1.30

    def test_two_events(self):
        pt = PenaltyTracker()
        pt.record_event()
        pt.record_event()
        assert pt.get_penalty_factor() == 1.65

    def test_four_events(self):
        pt = PenaltyTracker()
        for _ in range(4):
            pt.record_event()
        assert pt.get_penalty_factor() == 2.00

    def test_recent_event_count(self):
        pt = PenaltyTracker()
        pt.record_event()
        pt.record_event()
        pt.record_event()
        assert pt.recent_event_count() == 3

    def test_thread_safety(self):
        pt = PenaltyTracker()
        errors = []

        def add_events():
            try:
                for _ in range(100):
                    pt.record_event()
                    pt.get_penalty_factor()
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=add_events) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
        assert pt.recent_event_count() == 400


# ---------------------------------------------------------------------------
# DualWindowThrottle — max wait timeout and thread safety
# ---------------------------------------------------------------------------


class TestDualWindowThrottle:

    def test_under_limit_no_wait(self):
        dwt = DualWindowThrottle(short_window_sec=1.0, short_max=5,
                                  long_window_sec=10.0, long_max=100)
        waited = dwt.wait_if_needed()
        assert waited == 0.0

    def test_max_wait_timeout(self):
        dwt = DualWindowThrottle(short_window_sec=600.0, short_max=1,
                                  long_window_sec=600.0, long_max=1)
        dwt.wait_if_needed()  # fills both windows
        import javdb.spider.runtime.sleep as sm
        original = sm.THROTTLE_MAX_WAIT
        sm.THROTTLE_MAX_WAIT = 2.0  # override to 2s for fast test
        try:
            start = time.monotonic()
            waited = dwt.wait_if_needed()
            elapsed = time.monotonic() - start
            assert elapsed >= 1.5
            assert elapsed < 5.0
            assert waited >= 1.5
        finally:
            sm.THROTTLE_MAX_WAIT = original

    def test_thread_safety(self):
        dwt = DualWindowThrottle(short_window_sec=0.5, short_max=50,
                                  long_window_sec=10.0, long_max=200)
        errors = []

        def do_requests():
            try:
                for _ in range(20):
                    dwt.wait_if_needed()
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=do_requests) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0


# ---------------------------------------------------------------------------
# TripleWindowThrottle — bisect-based window counting (W4.2a)
# ---------------------------------------------------------------------------


class TestTripleWindowThrottleBisect:
    """Pin the W4.2a internal representation + window-boundary semantics.

    Behaviour must match the pre-bisect ``sum(1 for t in ts if t >= threshold)``
    contract exactly — anything inside ``[now - window, now]`` is counted,
    samples strictly older than the threshold are not.
    """

    def test_internal_storage_is_list(self):
        """The bisect optimisation requires a sorted random-access container."""
        twt = TripleWindowThrottle()
        assert isinstance(twt._timestamps, list)

    def test_short_window_correctness_with_aged_samples(self):
        """Samples older than ``short_window`` must not count against ``short_max``."""
        twt = TripleWindowThrottle(
            short_window_sec=0.1, short_max=2,
            long_window_sec=600.0, long_max=999,
            extra_window_sec=3600.0, extra_max=999,
        )
        # Saturate the short window.
        twt.wait_if_needed()
        twt.wait_if_needed()
        # Let the two samples age past the short window.
        time.sleep(0.15)
        # bisect_left must place the threshold past both samples → count = 0
        start = time.monotonic()
        waited = twt.wait_if_needed()
        elapsed = time.monotonic() - start
        assert waited == 0.0
        assert elapsed < 0.05

    def test_purge_removes_extra_window_prefix(self):
        """``_purge`` deletes all samples older than ``extra_window``."""
        twt = TripleWindowThrottle(
            short_window_sec=0.05, short_max=999,
            long_window_sec=0.05, long_max=999,
            extra_window_sec=0.1, extra_max=999,
        )
        twt.wait_if_needed()
        twt.wait_if_needed()
        assert len(twt._timestamps) == 2
        time.sleep(0.15)  # both samples now older than extra_window
        # Any subsequent call must purge them before appending the new one.
        twt.wait_if_needed()
        assert len(twt._timestamps) == 1

    def test_purge_keeps_fresh_samples(self):
        """``_purge`` is a prefix delete — never drops in-window samples."""
        twt = TripleWindowThrottle(
            short_window_sec=999.0, short_max=999,
            long_window_sec=999.0, long_max=999,
            extra_window_sec=999.0, extra_max=999,
        )
        for _ in range(5):
            twt.wait_if_needed()
        assert len(twt._timestamps) == 5
        # _purge with samples well inside extra_window must be a no-op.
        twt._purge(time.monotonic())
        assert len(twt._timestamps) == 5

    def test_window_count_matches_legacy_sum_semantics(self):
        """Reproduce the old sum()-with-inequality semantics via direct seeding.

        bisect_left finds the first index where ``timestamp >= threshold``,
        so the count returned by ``len - bisect_left`` must equal
        ``sum(1 for t in ts if t >= threshold)``.
        """
        import bisect

        twt = TripleWindowThrottle()
        now = 1000.0
        # Hand-craft a sorted timestamp list bracketing the threshold.
        twt._timestamps = [
            now - 100.0,  # well outside
            now - 30.0,   # exactly at short_window boundary (30 s)
            now - 29.999,  # just inside
            now - 10.0,
            now - 0.1,
        ]
        threshold = now - twt.short_window  # = now - 30.0
        idx = bisect.bisect_left(twt._timestamps, threshold)
        bisect_count = len(twt._timestamps) - idx
        # Reference: the old code path used >=.
        legacy_count = sum(1 for t in twt._timestamps if t >= threshold)
        assert bisect_count == legacy_count

    def test_monotonic_append_preserves_sort_order(self):
        """``time.monotonic`` is non-decreasing, so the list stays sorted."""
        twt = TripleWindowThrottle(short_max=99)  # the default would really wait
        for _ in range(20):
            twt.wait_if_needed()
        assert twt._timestamps == sorted(twt._timestamps)


# ---------------------------------------------------------------------------
# MovieSleepManager — session drift
# ---------------------------------------------------------------------------


class TestSessionDrift:

    def test_drift_shifts_base(self):
        """Multiple instances should have slightly different base ranges."""
        bases = set()
        for _ in range(20):
            mgr = MovieSleepManager(10.0, 20.0)
            bases.add(round(mgr.base_min, 2))
        assert len(bases) > 3


# ---------------------------------------------------------------------------
# Cap & ceiling
# ---------------------------------------------------------------------------


class TestFixedPace:
    """ADR-067 D1: one pace, whatever the queue size."""

    def test_default_pace(self):
        mgr = MovieSleepManager(_BASE_MIN, _BASE_MAX)
        samples = [mgr.get_sleep_time() for _ in range(5000)]  # no micro-breaks
        assert min(samples) >= 7.9 and max(samples) <= 34.9
        # About 1.6 s of fetching on top gives the 20.9 s per page of the ADR.
        assert 18.0 <= sum(samples) / len(samples) <= 21.0


class TestCapAndCeiling:

    def test_composite_cap_value(self):
        assert COMPOSITE_MULTIPLIER_CAP == 10.0

    def test_absolute_max_sleep_value(self):
        assert ABSOLUTE_MAX_SLEEP == 200.0

    def test_cooldown_max_value(self):
        assert COOLDOWN_MAX == 45.0

    def test_cap_limits_effective_range(self):
        """operator 9.0 × penalty 2.0 = 18.0, capped at 10.0."""
        pt = PenaltyTracker()
        for _ in range(10):
            pt.record_event()
        mgr = MovieSleepManager(8.0, 25.0, penalty_tracker=pt)
        mgr.set_global_factor(9.0)
        assert mgr._effective_range()[1] == round(mgr.base_max * COMPOSITE_MULTIPLIER_CAP, 2)

    def test_get_sleep_time_respects_absolute_max(self):
        """All samples (including micro-breaks) must not exceed ABSOLUTE_MAX_SLEEP."""
        pt = PenaltyTracker()
        for _ in range(10):
            pt.record_event()
        mgr = MovieSleepManager(8.0, 25.0, penalty_tracker=pt)
        mgr.set_global_factor(9.0)

        normal_count = 0
        for _ in range(2000):
            mgr.record_parsed_movie()
            t = mgr.get_sleep_time()
            assert t <= ABSOLUTE_MAX_SLEEP, (
                f"Sleep {t} exceeds ABSOLUTE_MAX_SLEEP ({ABSOLUTE_MAX_SLEEP})"
            )
            eff_min, eff_max = mgr._effective_range()
            if t <= eff_max + 1:
                normal_count += 1
        assert normal_count > 1800


# ---------------------------------------------------------------------------
# Micro-break
# ---------------------------------------------------------------------------


class TestMicroBreak:

    def test_micro_break_occurs(self):
        """Over many samples, ~4% should be micro-breaks (above eff_max)."""
        mgr = MovieSleepManager(8.0, 25.0)
        eff_min, eff_max = mgr._effective_range()

        micro_count = 0
        total = 5000
        for _ in range(total):
            mgr.record_parsed_movie()
            t = mgr.get_sleep_time()
            if t > eff_max + MICRO_BREAK_EXTRA_MIN - 1:
                micro_count += 1

        ratio = micro_count / total
        assert 0.01 < ratio < 0.10, (
            f"Micro-break ratio {ratio:.3f} outside expected range"
        )

    def test_micro_break_above_eff_max(self):
        """Micro-breaks must be >= MICRO_BREAK_FLOOR."""
        mgr = MovieSleepManager(8.0, 25.0)
        for _ in range(500):
            mgr.record_parsed_movie()
            t = mgr.get_sleep_time()
            eff_min, eff_max = mgr._effective_range()
            if t > eff_max + 5:
                assert t >= MICRO_BREAK_FLOOR - 1, (
                    f"Micro-break {t:.2f} below floor {MICRO_BREAK_FLOOR}"
                )

    def test_micro_break_above_eff_max_when_slowed_down(self):
        """With a slowed-down range, micro-breaks must be above eff_max (capped at ABSOLUTE_MAX_SLEEP)."""
        mgr = MovieSleepManager(8.0, 25.0)
        mgr.set_global_factor(3.0)
        eff_min, eff_max = mgr._effective_range()

        for _ in range(500):
            mgr.record_parsed_movie()
            t = mgr.get_sleep_time()
            assert t <= ABSOLUTE_MAX_SLEEP, (
                f"Sleep {t} exceeds ABSOLUTE_MAX_SLEEP ({ABSOLUTE_MAX_SLEEP})"
            )
            if t > eff_max + 5:
                expected_floor = min(eff_max + MICRO_BREAK_EXTRA_MIN - 1, ABSOLUTE_MAX_SLEEP)
                assert t >= expected_floor


# ---------------------------------------------------------------------------
# TripleWindowThrottle.set_runner_scale
# ---------------------------------------------------------------------------


class TestRunnerScale:

    def test_single_runner_no_change(self):
        twt = TripleWindowThrottle()
        twt.set_runner_scale(1)
        assert twt.long_max == 22
        assert twt.extra_max == 110

    def test_three_runners_divides_long_and_extra(self):
        twt = TripleWindowThrottle()
        twt.set_runner_scale(3)
        assert twt.long_max == 7
        assert twt.extra_max == 36

    def test_five_runners(self):
        twt = TripleWindowThrottle()
        twt.set_runner_scale(5)
        assert twt.long_max == 4
        assert twt.extra_max == 22

    def test_minimum_one(self):
        twt = TripleWindowThrottle(long_max=2, extra_max=3)
        twt.set_runner_scale(9999)
        assert twt.long_max == 1
        assert twt.extra_max == 1

    def test_short_max_unaffected(self):
        twt = TripleWindowThrottle()
        twt.set_runner_scale(5)
        assert twt.short_max == 3

    def test_zero_runners_treated_as_one(self):
        twt = TripleWindowThrottle()
        twt.set_runner_scale(0)
        assert twt.long_max == 22
        assert twt.extra_max == 110

    def test_negative_runners_treated_as_one(self):
        twt = TripleWindowThrottle()
        twt.set_runner_scale(-3)
        assert twt.long_max == 22
        assert twt.extra_max == 110
