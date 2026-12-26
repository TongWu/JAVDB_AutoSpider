"""FastAPI route inspection helpers for tests."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any


def iter_effective_routes(app: Any) -> Iterator[Any]:
    """Yield concrete routes across FastAPI eager and lazy router internals."""
    for route in app.routes:
        # effective_candidates() holds bare candidates without a path since 0.168.5.
        effective_route_contexts = getattr(route, "effective_route_contexts", None)
        if callable(effective_route_contexts):
            yield from effective_route_contexts()
        else:
            yield route


def route_paths(app: Any) -> set[str]:
    return {
        path
        for route in iter_effective_routes(app)
        if isinstance(path := getattr(route, "path", None), str)
    }
