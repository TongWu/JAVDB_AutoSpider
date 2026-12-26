"""Rules that keep bulk jobs out of production's way (ADR-067 D3, D5, D6).

A bulk job fetches far more pages than a daily run: a backfill or a metadata
crawl.  Its bans hit the production runners too, so it asks
:meth:`BulkGuard.check` before going on.  Runs without a proxy need no guard.
"""

from __future__ import annotations

import time
from datetime import datetime, time as clock, timedelta, timezone
from typing import Optional

from javdb.proxy.ban_manager import install_rust_ban_dispatch, local_bans
from javdb.spider.runtime.sleep import _proxy_records

SGT = timezone(timedelta(hours=8))
# DailyIngestion starts at 20:00; SubscriptionMonitor starts at 22:00 and has
# finished by 22:07 so far.
QUIET_FROM = clock(19, 40)
QUIET_UNTIL = clock(22, 30)
# The largest exposure tested: requests per proxy in 24 h.
REQUEST_BUDGET = 2400
SIGNAL_WINDOW_SEC = 600.0
PAUSE_SEC = 1800.0


class BulkStop(Exception):
    """The job must stop here; the message says why."""


class BulkGuard:
    """Decides whether a bulk job may go on.

    shortcut: the budget counts the whole job, not a rolling 24 h; count per
    hour if a job ever has to run for longer than a day. The one pause is per
    process; pass it on like the request count if batches ever hide a pattern.
    """

    def __init__(self, requests_so_far: int = 0) -> None:
        install_rust_ban_dispatch()  # fills local_bans, coordinator or not
        self._requests_before = requests_so_far
        self._bans_before = set(local_bans)
        self._resume_at: Optional[float] = None

    def requests_per_proxy(self) -> int:
        """Requests of the busiest proxy, earlier processes of the job included."""
        return self._requests_before + max(
            (record.requests for record in list(_proxy_records.values())), default=0,
        )

    def check(self, now: Optional[datetime] = None) -> float:
        """Return the seconds to pause (0: go on), or raise :class:`BulkStop`."""
        if banned := set(local_bans) - self._bans_before:
            raise BulkStop(f"proxy banned: {', '.join(sorted(banned))}")
        now = (now or datetime.now(SGT)).astimezone(SGT)
        self._stop_if_quiet(now)
        if self.requests_per_proxy() >= REQUEST_BUDGET:
            raise BulkStop(f"budget of {REQUEST_BUDGET} requests per proxy in 24 h used up")

        t = time.monotonic()
        if self._resume_at is not None and t < self._resume_at:
            return self._resume_at - t
        records = [r for r in list(_proxy_records.values()) if r.requests]
        signals = sum(
            1 for r in records
            if r.penalty.last_event_at is not None
            and t - r.penalty.last_event_at < SIGNAL_WINDOW_SEC
        )
        if signals < 2:
            return 0.0
        # Most of the pool at once is a site-wide wall, not a few tired proxies.
        if self._resume_at is not None or signals * 2 > len(records):
            raise BulkStop(f"JavDB pushed back against {signals} proxies within 10 minutes")
        # The workers go on by themselves when the pause ends.
        self._stop_if_quiet(now + timedelta(seconds=PAUSE_SEC))
        self._resume_at = t + PAUSE_SEC
        return PAUSE_SEC

    @staticmethod
    def _stop_if_quiet(when: datetime) -> None:
        if QUIET_FROM <= when.time() < QUIET_UNTIL:
            raise BulkStop(
                f"{QUIET_FROM:%H:%M} to {QUIET_UNTIL:%H:%M} Singapore time is "
                "reserved for the daily runs"
            )
