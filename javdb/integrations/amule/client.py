"""Thin client for aMule's REST daemon, ``amuleapi`` (aMule 3.1+, ADR-064).

Only reads state and adds links: it has no call that can delete or pause.
Errors never carry the host, because ``requests`` puts it in exception text.
"""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import urlsplit

import requests

_TIMEOUT = 30
_API_SUFFIX = "/api/v1"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
# amuleapi returns only 100 rows unless a limit is given; this is its maximum.
_ALL_ROWS = 1_000_000_000


class AmuleApiError(RuntimeError):
    """A failed amuleapi call; ``code`` is amuleapi's error code, if it sent one."""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def normalize_api_url(url: Any) -> str:
    """Return ``https://host[/path]/api/v1``; plain http only for loopback."""
    base = str(url or "").strip().rstrip("/")
    parts = urlsplit(base)
    if parts.scheme != "https" and not (
        parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS
    ):
        raise ValueError("AMULE_API_URL must start with https:// (http:// only for localhost)")
    if not parts.hostname:
        raise ValueError("AMULE_API_URL must include a host")
    return base if base.endswith(_API_SUFFIX) else base + _API_SUFFIX


def number_in(body: dict, group: str, field: str) -> Optional[float]:
    """``body[group][field]`` when it is a number, else None."""
    values = body.get(group)
    value = values.get(field) if isinstance(values, dict) else None
    return value if isinstance(value, (int, float)) else None


class AmuleApiClient:
    def __init__(self, base_url: str, password: str) -> None:
        self._base = normalize_api_url(base_url)
        self._password = password
        self._session = requests.Session()
        self._logged_in = False

    def _send(self, method: str, path: str, **kwargs) -> tuple[int, dict]:
        try:
            # A redirect would resend the password or token to another address.
            resp = self._session.request(
                method, self._base + path, timeout=_TIMEOUT, allow_redirects=False, **kwargs
            )
        except requests.RequestException as exc:
            raise AmuleApiError(f"aMule API unreachable ({type(exc).__name__})") from None
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise AmuleApiError(f"aMule API returned HTTP {resp.status_code} without a JSON object")
        return resp.status_code, body

    def _call(self, method: str, path: str, **kwargs) -> dict:
        status, body = self._send(method, path, **kwargs)
        if not 200 <= status < 300:
            error = body.get("error")
            code = str(error.get("code") or "") if isinstance(error, dict) else ""
            raise AmuleApiError(f"aMule API returned HTTP {status} {code}".rstrip(), code)
        return body

    def _login(self) -> None:
        # Once per client: amuleapi locks an address out after 5 bad logins.
        if self._logged_in:
            return
        body = self._call(
            "POST", "/auth/login?include_token=true", json={"password": self._password}
        )
        if not body.get("token"):
            raise AmuleApiError("aMule API login returned no token")
        self._session.headers["Authorization"] = f"Bearer {body['token']}"
        self._logged_in = True

    def status(self) -> dict:
        """Connection state, speeds and free disk space."""
        self._login()
        return self._call("GET", "/status")

    def downloads(self) -> list[dict]:
        """Every queue entry, including finished ones not yet cleared."""
        self._login()
        body = self._call("GET", "/downloads", params={"status": "all", "limit": _ALL_ROWS})
        rows = body.get("downloads")
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and isinstance(row.get("hash"), str) for row in rows
        ):
            raise AmuleApiError("aMule API returned no valid download list")
        return rows

    def find(self, ed2k_hash: str) -> Optional[dict]:
        """The file with this hash from the queue or the shared files, else None."""
        self._login()
        for collection in ("downloads", "shared"):
            try:
                return self._call("GET", f"/{collection}/{ed2k_hash}")
            except AmuleApiError as exc:
                if exc.code != "not_found":
                    raise
        return None

    def category_index(self, name: str) -> int:
        """Index of the category with this name; 0, the default one, when there is none."""
        self._login()
        rows = self._call("GET", "/categories", params={"limit": _ALL_ROWS}).get("categories")
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and isinstance(row.get("index"), int) for row in rows
        ):
            raise AmuleApiError("aMule API returned no valid category list")
        return next((row["index"] for row in rows if row.get("name") == name), 0)

    def add_link(self, link: str, category_index: int = 0) -> None:
        """Queue one link; raises ``AmuleApiError`` when aMule does not take it."""
        self._login()
        status, body = self._send(
            "POST", "/downloads", json={"links": [link], "category_index": category_index}
        )
        results = body.get("results")
        item = results[0] if isinstance(results, list) and results else body
        if not isinstance(item, dict):
            raise AmuleApiError("aMule API returned an invalid result for the link")
        if item.get("ok") is True:
            return
        error = item.get("error")
        code = str(error.get("code") or "") if isinstance(error, dict) else ""
        raise AmuleApiError(f"aMule did not accept the link (HTTP {status} {code})", code)
