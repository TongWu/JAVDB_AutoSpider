"""Startup ``/health`` probes retry transient failures.

A single dropped probe used to fail a whole ``STORAGE_BACKEND=d1`` run:
``create_movie_claim_client_with_mode_from_env`` returned no client and
``enforce_movie_claim_for_d1`` raised (Daily Ingestion run 40684395322).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import requests

from javdb.proxy.coordinator.do_client_base import BaseDOClient
from javdb.proxy.coordinator.proxy_coordinator_client import ProxyCoordinatorClient


def _resp(status: int) -> MagicMock:
    return MagicMock(status_code=status, headers={})


def test_base_health_check_recovers_from_transient_failures():
    c = BaseDOClient("https://coord.test", "t")
    flaky = [requests.Timeout("blip"), _resp(503), _resp(200)]
    with patch.object(c._session, "get", side_effect=flaky) as get:
        assert c.health_check() is True
    assert get.call_count == 3


def test_base_health_check_gives_up_after_three_attempts():
    c = BaseDOClient("https://coord.test", "t")
    with patch.object(
        c._session, "get", side_effect=requests.ConnectionError("down"),
    ) as get:
        assert c.health_check() is False
    assert get.call_count == 3


def test_base_health_check_does_not_retry_after_success():
    c = BaseDOClient("https://coord.test", "t")
    with patch.object(c._session, "get", return_value=_resp(200)) as get:
        assert c.health_check() is True
    assert get.call_count == 1


def test_proxy_coordinator_health_check_also_retries():
    c = ProxyCoordinatorClient(
        base_url="https://coord.test", token="t", async_workers=1,
    )
    try:
        flaky = [requests.Timeout("blip"), _resp(200)]
        with patch.object(c._session, "get", side_effect=flaky) as get:
            assert c.health_check() is True
        assert get.call_count == 2
    finally:
        c.close()
