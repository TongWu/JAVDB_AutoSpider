"""Login-path Cloudflare handling — BFR-025 follow-up."""

from unittest.mock import MagicMock, patch

import pytest

import javdb.spider.auth.login as login


MANAGED_CHALLENGE_HTML = (
    '<!DOCTYPE html><html lang="en-US"><head><title>Just a moment...</title>'
    '</head><body></body></html>'
)


class TestLoginSeesTheManagedChallenge:
    """The login path kept a second, stricter copy of the predicate.

    It required 'Security Verification' AND 'turnstile'; the managed-challenge
    page carries neither, so login could not see the wall the spider was
    hitting (BFR-024 fixed only the fetch layer).
    """

    def _response(self, status, text, server=''):
        response = MagicMock()
        response.status_code = status
        response.text = text
        response.headers = {'server': server}
        return response

    def test_managed_challenge_with_200_is_detected(self):
        assert login._is_cloudflare_challenge(
            self._response(200, MANAGED_CHALLENGE_HTML),
        ) is True

    def test_legacy_turnstile_page_still_detected(self):
        html = '<html><title>Security Verification</title><div class="cf-turnstile"></div></html>'
        assert login._is_cloudflare_challenge(self._response(200, html)) is True

    def test_403_from_cloudflare_still_detected(self):
        assert login._is_cloudflare_challenge(
            self._response(403, 'blocked', server='cloudflare'),
        ) is True

    def test_ordinary_page_is_not_a_challenge(self):
        html = '<html><body><div class="movie-list"></div></body></html>'
        assert login._is_cloudflare_challenge(self._response(200, html)) is False


class TestWarmupHonoursTheProxyTunnel:
    """CF_BYPASS_VIA_PROXY rewrites the bypass URL to 127.0.0.1.

    Dialling that directly reaches the *runner's* loopback, where nothing
    listens — so the warmup could only ever fail once the flag was turned on,
    and blocked for the full 120s timeout doing it.
    """

    def _handler(self, via_proxy):
        from javdb.infra.request import RequestConfig, RequestHandler

        return RequestHandler(config=RequestConfig(
            cf_bypass_enabled=True, cf_bypass_via_proxy=via_proxy,
            use_curl_cffi=False,
        ))

    def test_request_is_tunnelled_through_the_proxy(self):
        handler = self._handler(via_proxy=True)
        proxies = {'http': 'http://10.0.0.5:7890', 'https': 'http://10.0.0.5:7890'}

        with patch.object(login.requests, 'get') as mock_get:
            mock_get.return_value = MagicMock(status_code=200, content=b'x' * 2000)
            assert login._attempt_cf_warmup(
                handler, 'https://javdb.com/', proxies,
            ) is True

        url, kwargs = mock_get.call_args[0][0], mock_get.call_args[1]
        assert url.startswith('http://127.0.0.1:8000/html?url=')
        assert kwargs['proxies'] == proxies
        # Split timeout, not the old scalar 120.
        assert isinstance(kwargs['timeout'], tuple)

    def test_direct_dial_when_the_tunnel_is_off(self):
        handler = self._handler(via_proxy=False)
        proxies = {'http': 'http://10.0.0.5:7890', 'https': 'http://10.0.0.5:7890'}

        with patch.object(login.requests, 'get') as mock_get:
            mock_get.return_value = MagicMock(status_code=200, content=b'x' * 2000)
            login._attempt_cf_warmup(handler, 'https://javdb.com/', proxies)

        url, kwargs = mock_get.call_args[0][0], mock_get.call_args[1]
        assert url.startswith('http://10.0.0.5:8000/html?url=')
        assert kwargs['proxies'] is None


class TestLoginPostReportsCfMitigated:
    """An origin 403 behind Cloudflare must be distinguishable from a CF block (BFR-051)."""

    class _Resp:
        def __init__(self, status, text='', headers=None):
            self.status_code, self.text = status, text
            self.headers = {'server': 'cloudflare', **(headers or {})}

    def _run(self, monkeypatch, post_headers):
        from types import SimpleNamespace
        from javdb.spider.auth import login as login_mod
        page = '<meta name="csrf-token" content="tok"><form action="/auth/signin"></form>'
        post = self._Resp(403, 'forbidden', post_headers)
        session = SimpleNamespace(get=lambda *a, **k: self._Resp(200, page), post=lambda *a, **k: post,
                                  cookies={})
        handler = SimpleNamespace(use_curl_cffi=True, curl_cffi_session=session, BROWSER_HEADERS={},
                                  config=SimpleNamespace(curl_cffi_impersonate='chrome'))
        monkeypatch.setattr(login_mod, '_create_handler', lambda: handler)
        return login_mod.login_javdb('u', 'p')

    def test_cloudflare_block_names_the_mitigation(self, monkeypatch):
        ok, _, msg = self._run(monkeypatch, {'cf-mitigated': 'challenge'})
        assert not ok and 'cf-mitigated=challenge' in msg and 'during login POST (HTTP 403' in msg

    def test_origin_403_shows_no_mitigation(self, monkeypatch):
        ok, _, msg = self._run(monkeypatch, {})
        assert not ok and 'cf-mitigated=none' in msg


class TestLoginRetriesWithCfClearance:
    """A challenged signin POST is retried once with the bypass service's clearance (BFR-051)."""

    BLOCK = (False, None, "Cloudflare challenge detected during login POST (HTTP 403, cf-mitigated=challenge).")

    def _run(self, monkeypatch, clearance, outcomes):
        from javdb.spider.auth import login as login_mod
        calls = []

        def fake_login(user, pw, proxies=None, cf_cookies=None, user_agent=None):
            calls.append((cf_cookies, user_agent))
            return outcomes[len(calls) - 1]

        monkeypatch.setattr(login_mod, 'login_javdb', fake_login)
        monkeypatch.setattr(login_mod, '_create_handler', lambda: None)
        monkeypatch.setattr(login_mod, '_fetch_cf_clearance', lambda *a, **k: clearance)
        result = login_mod.login_with_retry('u', 'p', max_retries=3, proxies={'https': 'http://1.2.3.4:1'})
        return result, calls

    def test_clearance_cookies_and_ua_are_used_on_retry(self, monkeypatch):
        clearance = ({'cf_clearance': 'abc'}, 'UA/1')
        (ok, _, _), calls = self._run(monkeypatch, clearance, [self.BLOCK, (True, 'cookie', 'Login successful')])
        assert ok and calls == [(None, None), ({'cf_clearance': 'abc'}, 'UA/1')]

    def test_no_clearance_stops_after_the_block(self, monkeypatch):
        (ok, _, _), calls = self._run(monkeypatch, None, [self.BLOCK, self.BLOCK])
        assert not ok and len(calls) == 1

    def test_still_blocked_with_clearance_stops(self, monkeypatch):
        (ok, _, _), calls = self._run(monkeypatch, ({'cf_clearance': 'x'}, ''), [self.BLOCK, self.BLOCK, self.BLOCK])
        assert not ok and len(calls) == 2


def test_fetch_cf_clearance_reads_cookies_endpoint(monkeypatch):
    from types import SimpleNamespace
    from javdb.spider.auth import login as login_mod
    seen = {}
    handler = SimpleNamespace(config=SimpleNamespace(cf_bypass_enabled=True),
                              get_cf_bypass_service_url=lambda ip: f'http://{ip}:8000',
                              _build_bypass_proxies=lambda proxies, ip: None)

    def fake_get(url, proxies=None, timeout=None):
        seen['url'] = url
        return SimpleNamespace(status_code=200, json=lambda: {'cookies': {'cf_clearance': 'c', '__cf_bm': 'b'},
                                                               'user_agent': 'UA'})

    monkeypatch.setattr(login_mod.requests, 'get', fake_get)
    got = login_mod._fetch_cf_clearance(handler, 'https://javdb.com/login', {'https': 'http://9.9.9.9:7890'})
    assert got == ({'cf_clearance': 'c'}, 'UA')  # only cf_clearance enters the login session
    assert seen['url'] == 'http://9.9.9.9:8000/cookies?url=https%3A%2F%2Fjavdb.com%2Flogin'


@pytest.mark.parametrize('payload', [None, [], {'cookies': ['cf_clearance']}, {'cookies': {'cf_clearance': 5}},
                                     {'cookies': {'__cf_bm': 'b'}}, {'cookies': {'cf_clearance': 'c'}},
                                     {'cookies': {'cf_clearance': 'c'}, 'user_agent': ''},
                                     {'cookies': {'cf_clearance': 'c'}, 'user_agent': 7}])
def test_fetch_cf_clearance_rejects_malformed_replies(monkeypatch, payload):
    from types import SimpleNamespace
    from javdb.spider.auth import login as login_mod
    handler = SimpleNamespace(config=SimpleNamespace(cf_bypass_enabled=True),
                              get_cf_bypass_service_url=lambda ip: 'http://h:8000',
                              _build_bypass_proxies=lambda proxies, ip: None)
    monkeypatch.setattr(login_mod.requests, 'get',
                        lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: payload))
    assert login_mod._fetch_cf_clearance(handler, 'https://javdb.com/login', None) is None


def test_clearance_cookie_domain_follows_base_url(monkeypatch):
    from types import SimpleNamespace
    from javdb.spider.auth import login as login_mod
    jar = []
    session = SimpleNamespace(get=lambda *a, **k: (_ for _ in ()).throw(RuntimeError('stop')),
                              cookies=SimpleNamespace(set=lambda n, v, domain=None: jar.append((n, v, domain))))
    handler = SimpleNamespace(use_curl_cffi=True, curl_cffi_session=session, BROWSER_HEADERS={},
                              config=SimpleNamespace(curl_cffi_impersonate='chrome'))
    monkeypatch.setattr(login_mod, '_create_handler', lambda: handler)
    monkeypatch.setattr(login_mod, 'BASE_URL', 'https://javdb521.com')
    login_mod.login_javdb('u', 'p', cf_cookies={'cf_clearance': 'c'}, user_agent='UA')
    assert jar == [('cf_clearance', 'c', '.javdb521.com')]
