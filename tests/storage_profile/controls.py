"""One-shot control points usable for faults or explicit interleavings."""
from collections import Counter
from threading import Lock


class InjectedFailure(RuntimeError):
    """A deliberate failure at a named storage boundary."""


class Controls:
    def __init__(self):
        self._actions = []
        self._lock = Lock()
        self.hits = Counter()

    def once(self, point, callback, *, logical_db=None, sql_contains=None):
        with self._lock:
            self._actions.append((point, logical_db, sql_contains, callback))

    def hit(self, point, *, logical_db=None, sql=None):
        callback = None
        with self._lock:
            self.hits[point] += 1
            for index, (name, database, fragment, action) in enumerate(self._actions):
                if (name == point and (database is None or database == logical_db)
                        and (fragment is None or fragment in (sql or ""))):
                    callback = action
                    self._actions.pop(index)
                    break
        # Never run callbacks under the control lock: they may coordinate threads.
        if callback is not None:
            callback(point=point, logical_db=logical_db, sql=sql)
