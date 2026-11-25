"""ADR-063 D5: classify a failed login so only a still-challenged signin POST blocks a proxy."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from javdb.spider.auth import login as login_mod
from javdb.spider.auth.login import classify_login_failure, last_login_failure_reason

POST_CHALLENGE = (
    "Cloudflare challenge detected during login POST (HTTP 403, "
    "cf-mitigated=challenge). The session may have expired or IP was flagged."
)
POST_ORIGIN_403 = POST_CHALLENGE.replace("cf-mitigated=challenge", "cf-mitigated=none")


@pytest.mark.parametrize(
    "message, clearance_used, expected",
    [
        (POST_CHALLENGE, True, "cf_challenge"),
        (POST_CHALLENGE, False, "other"),  # no clearance retry happened
        (POST_ORIGIN_403, True, "other"),  # origin 403, not a Cloudflare challenge
        ("Blocked by Cloudflare (HTTP 403). CF bypass warmup and cache refresh both failed.", False, "get_challenge"),
        ("Cloudflare challenge detected (HTTP 403). CF bypass warmup failed or service unavailable.", False, "get_challenge"),
        ("Network error: HTTPSConnectionPool(host='javdb.com')", False, "transport"),
        ("验证码错误", False, "captcha"),
        ("Invalid captcha", False, "captcha"),
        ("Login failed: Unrecognised sign-in response (HTTP 422) from /signin", False, "other"),
        (None, False, "other"),
    ],
)
def test_classify_login_failure(message, clearance_used, expected):
    assert classify_login_failure(message, clearance_used=clearance_used) == expected


def _run(monkeypatch, clearance, outcomes):
    calls = []

    def fake_login(user, pw, proxies=None, cf_cookies=None, user_agent=None):
        calls.append(cf_cookies)
        return outcomes[len(calls) - 1]

    monkeypatch.setattr(login_mod, "login_javdb", fake_login)
    monkeypatch.setattr(login_mod, "_create_handler", lambda: None)
    monkeypatch.setattr(login_mod, "_fetch_cf_clearance", lambda *a, **k: clearance)
    monkeypatch.setattr(login_mod.time, "sleep", lambda *_: None)
    result = login_mod.login_with_retry("u", "p", max_retries=3, proxies={"https": "http://1.2.3.4:1"})
    return result, calls


BLOCK = (False, None, POST_CHALLENGE)


def test_still_challenged_after_clearance_is_cf_challenge(monkeypatch):
    (ok, _, _), calls = _run(monkeypatch, ({"cf_clearance": "x"}, "UA"), [BLOCK, BLOCK])
    assert not ok and len(calls) == 2
    assert last_login_failure_reason() == "cf_challenge"


def test_challenged_with_no_clearance_available_is_not_a_block(monkeypatch):
    (ok, _, _), calls = _run(monkeypatch, None, [BLOCK])
    assert not ok and len(calls) == 1
    assert last_login_failure_reason() == "other"


def test_success_clears_the_reason(monkeypatch):
    login_mod._LAST_FAILURE.reason = "cf_challenge"
    (ok, _, _), _ = _run(monkeypatch, None, [(True, "cookie", "Login successful")])
    assert ok
    assert last_login_failure_reason() is None


def test_attempt_login_refresh_copies_the_reason_to_the_runtime(monkeypatch):
    from javdb.spider.fetch import session as session_mod
    from javdb.spider.runtime.context import LoginRunState

    login_ctx = LoginRunState()
    runtime = SimpleNamespace(login=login_ctx, services=SimpleNamespace(proxy_pool=None))
    monkeypatch.setattr(session_mod, "_resolve_runtime", lambda r: runtime)
    monkeypatch.setattr(session_mod, "_login_state", lambda r: login_ctx)
    monkeypatch.setattr(session_mod, "_runtime_services", lambda r: runtime.services)
    monkeypatch.setattr(session_mod, "LOGIN_FEATURE_AVAILABLE", True)
    monkeypatch.setattr(session_mod, "JAVDB_USERNAME", "u")
    monkeypatch.setattr(session_mod, "JAVDB_PASSWORD", "p")

    def fake_login_with_retry(user, pw, proxies=None):
        login_mod._LAST_FAILURE.reason = "cf_challenge"
        return False, None, POST_CHALLENGE

    monkeypatch.setattr(login_mod, "login_with_retry", fake_login_with_retry)
    ok, cookie, _ = session_mod.attempt_login_refresh(
        explicit_proxies={"https": "http://1.2.3.4:1"}, explicit_proxy_name="P1",
        publish_to_do=False, persist_api_store=False, persist_config_file=False,
    )
    assert not ok and cookie is None
    assert login_ctx.last_login_failure_reason == "cf_challenge"


def test_deadline_stops_new_attempts(monkeypatch):
    called = []

    def fake_login(*a, **k):
        called.append(1)
        return (True, "cookie", "Login successful")

    monkeypatch.setattr(login_mod, "login_javdb", fake_login)
    monkeypatch.setattr(login_mod.time, "sleep", lambda *_: None)
    ok, cookie, message = login_mod.login_with_retry(
        "u", "p", max_retries=3, deadline=login_mod.time.monotonic() - 1,
    )
    assert not ok and cookie is None and not called
    assert "deadline" in message.lower()
    assert last_login_failure_reason() == "other"


def test_deadline_in_the_future_does_not_change_behaviour(monkeypatch):
    monkeypatch.setattr(login_mod, "login_javdb", lambda *a, **k: (True, "cookie", "Login successful"))
    ok, cookie, _ = login_mod.login_with_retry(
        "u", "p", max_retries=3, deadline=login_mod.time.monotonic() + 60,
    )
    assert ok and cookie == "cookie"


def test_attempt_login_refresh_forwards_the_deadline(monkeypatch):
    from javdb.spider.fetch import session as session_mod
    from javdb.spider.runtime.context import LoginRunState

    login_ctx = LoginRunState()
    runtime = SimpleNamespace(login=login_ctx, services=SimpleNamespace(proxy_pool=None))
    monkeypatch.setattr(session_mod, "_resolve_runtime", lambda r: runtime)
    monkeypatch.setattr(session_mod, "_login_state", lambda r: login_ctx)
    monkeypatch.setattr(session_mod, "_runtime_services", lambda r: runtime.services)
    monkeypatch.setattr(session_mod, "LOGIN_FEATURE_AVAILABLE", True)
    monkeypatch.setattr(session_mod, "JAVDB_USERNAME", "u")
    monkeypatch.setattr(session_mod, "JAVDB_PASSWORD", "p")
    seen = {}

    def fake_login_with_retry(user, pw, proxies=None, deadline=None):
        seen["deadline"] = deadline
        return False, None, "boom"

    monkeypatch.setattr(login_mod, "login_with_retry", fake_login_with_retry)
    session_mod.attempt_login_refresh(
        explicit_proxies={"https": "http://1.2.3.4:1"}, explicit_proxy_name="P1",
        publish_to_do=False, persist_api_store=False, persist_config_file=False,
        deadline=123.5,
    )
    assert seen["deadline"] == 123.5


@pytest.mark.parametrize("exc_name", ["ProxyError", "Timeout", "ConnectionError"])
def test_curl_cffi_network_errors_are_transport(monkeypatch, exc_name):
    """curl_cffi's exceptions do not subclass requests.RequestException (Codex, #359)."""
    from curl_cffi.requests import exceptions as curl_exc

    class _Handler:
        use_curl_cffi = True
        BROWSER_HEADERS = {}

        class config:  # noqa: N801
            curl_cffi_impersonate = "chrome"

        class _Session:
            cookies = SimpleNamespace(set=lambda *a, **k: None)

            def get(self, *a, **k):
                raise getattr(curl_exc, exc_name)("proxy unreachable")

        curl_cffi_session = _Session()

    monkeypatch.setattr(login_mod, "_create_handler", lambda: _Handler())
    ok, cookie, message = login_mod.login_javdb("u", "p", proxies={"https": "http://1.2.3.4:1"})
    assert not ok and cookie is None
    assert message.startswith("Network error")
    assert classify_login_failure(message, clearance_used=False) == "transport"


# ── CodeRabbit review of #359 ───────────────────────────────────────────────


def test_a_network_error_while_fetching_the_captcha_is_a_network_error(monkeypatch):
    from curl_cffi.requests import exceptions as curl_exc

    class _Session:
        def get(self, *a, **k):
            raise curl_exc.ProxyError("proxy unreachable")

    with pytest.raises(curl_exc.RequestException):
        login_mod.get_captcha_from_user("https://javdb.com/captcha", _Session(), {})


def test_login_javdb_reports_a_captcha_fetch_network_error_as_transport(monkeypatch):
    from curl_cffi.requests import exceptions as curl_exc

    monkeypatch.setattr(login_mod, "_create_handler", lambda: SimpleNamespace(
        use_curl_cffi=False, curl_cffi_session=None, BROWSER_HEADERS={}, config=SimpleNamespace(),
    ))
    page = SimpleNamespace(
        status_code=200, text="<html></html>", content=b"", headers={}, url="https://javdb.com/login",
    )

    class _Session:
        cookies = SimpleNamespace(set=lambda *a, **k: None)
        headers = {}

        def get(self, *a, **k):
            return page

    monkeypatch.setattr(login_mod.requests, "Session", lambda: _Session())
    monkeypatch.setattr(login_mod, "_is_cloudflare_challenge", lambda r: False)
    monkeypatch.setattr(login_mod, "find_captcha_url", lambda soup: "https://javdb.com/captcha")
    monkeypatch.setattr(
        login_mod, "get_captcha_from_user",
        lambda *a, **k: (_ for _ in ()).throw(curl_exc.ProxyError("down")),
    )
    ok, _, message = login_mod.login_javdb("u", "p")
    assert not ok and message.startswith("Network error")
    assert classify_login_failure(message, clearance_used=False) == "transport"


def test_login_javdb_sends_no_signin_post_once_the_deadline_has_passed(monkeypatch):
    posted = []

    monkeypatch.setattr(login_mod, "_create_handler", lambda: SimpleNamespace(
        use_curl_cffi=False, curl_cffi_session=None, BROWSER_HEADERS={}, config=SimpleNamespace(),
    ))
    page = SimpleNamespace(
        status_code=200, text="<html></html>", content=b"", headers={}, url="https://javdb.com/login",
    )

    class _Session:
        cookies = SimpleNamespace(set=lambda *a, **k: None)
        headers = {}

        def get(self, *a, **k):
            return page

        def post(self, *a, **k):
            posted.append(1)
            raise AssertionError("signin POST must not be sent after the deadline")

    monkeypatch.setattr(login_mod.requests, "Session", lambda: _Session())
    monkeypatch.setattr(login_mod, "_is_cloudflare_challenge", lambda r: False)
    monkeypatch.setattr(login_mod, "find_captcha_url", lambda soup: None)
    monkeypatch.setattr(login_mod, "find_signin_action", lambda soup: "/signin")
    ok, cookie, message = login_mod.login_javdb(
        "u", "p", deadline=login_mod.time.monotonic() - 1,
    )
    assert not ok and cookie is None and posted == []
    assert "deadline" in message.lower()
    assert classify_login_failure(message, clearance_used=False) == "other"


def test_login_with_retry_forwards_the_deadline_to_login_javdb(monkeypatch):
    seen = {}

    def fake(user, pw, proxies=None, cf_cookies=None, user_agent=None, deadline=None):
        seen["deadline"] = deadline
        return True, "cookie", "Login successful"

    monkeypatch.setattr(login_mod, "login_javdb", fake)
    login_mod.login_with_retry("u", "p", deadline=login_mod.time.monotonic() + 100)
    assert seen["deadline"] is not None
