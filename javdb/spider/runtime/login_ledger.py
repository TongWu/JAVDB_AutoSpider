"""Process-wide login attempt ledger (ADR-063 D7).

Backfill builds a fresh runtime per 50-movie chunk, so counters kept on the
runtime reset every chunk and the per-process bound on signin POSTs stops
meaning anything.  These counters live for the whole Python process instead;
``LoginRunState`` points at them.
"""

from __future__ import annotations

import threading


class ProcessLoginLedger:
    def __init__(self) -> None:
        self.attempts_per_proxy: dict[str, int] = {}
        self.total_attempts: int = 0
        # Distinct proxies that started a login in this process (ADR-063 D7).
        self.candidates_tried: set[str] = set()
        self.lock = threading.Lock()

    def try_reserve(self, proxy_name: str, limit: int | None) -> bool:
        """Atomically take a candidate slot; ``limit=None`` never refuses.

        Coordinators in one process share the slots, so the check and the
        registration must be one step.
        """
        with self.lock:
            if proxy_name in self.candidates_tried:
                return True
            if limit is not None and len(self.candidates_tried) >= limit:
                return False
            self.candidates_tried.add(proxy_name)
            return True

    def reset(self) -> None:
        """Zero the ledger in place, so every holder of its objects sees it."""
        with self.lock:
            self.attempts_per_proxy.clear()
            self.total_attempts = 0
            self.candidates_tried.clear()


PROCESS_LOGIN_LEDGER = ProcessLoginLedger()
