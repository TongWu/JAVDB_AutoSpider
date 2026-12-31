"""Shared-session probe: outcome naming, stop rules, and no secrets in output."""
import itertools
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import time

import pytest

from apps.cli.ops import session_share_probe as ssp

IN = '<html><a href="/users/logout">x</a><a href="ed2k://f">e</a></html>'
ANON = '<html><title>ABC-123</title><a href="/login">x</a></html>'
CHALLENGE = '<html><title>Just a moment...</title></html>'


@pytest.mark.parametrize('status, headers, html, expected', [
    (200, {}, IN, 'logged_in'),
    # A signed-in page may still carry the region notice that is_login_page matches.
    (200, {}, IN + 'due to copyright restrictions not available in your country', 'logged_in'),
    (200, {}, ANON, 'anonymous'),
    (200, {}, '<html><title>登入 | JavDB</title></html>', 'login_wall'),
    (302, {'Location': 'https://javdb.com/login'}, '', 'login_wall'),
    (302, {'Location': 'https://javdb.com/'}, '', 'other'),
    (403, {'CF-Mitigated': 'challenge'}, '', 'cf_challenge'),
    (200, {}, CHALLENGE, 'cf_challenge'),
    (403, {}, '管理員禁止了你的訪問', 'ban_page'),
    (403, {}, 'Sorry, you have been blocked', 'blocked'),
    (404, {}, '', 'other'),
    (200, {}, '<html></html>', 'other'),
])
def test_classify(status, headers, html, expected):
    assert ssp.classify(status, headers, html) == expected


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setattr(ssp, 'PACE', (0.0, 0.001))
    monkeypatch.setattr(ssp, 'RETRY_WAIT', 0.0)
    monkeypatch.setattr(ssp, 'STEPS', ((2, 2), (None, 8)))

    def _make(reply, names='OABCD', versions=(7,), runners=lambda: []):
        """*reply* maps (proxy name, request number on that proxy) to a response."""
        seq = itertools.chain(versions, itertools.repeat(versions[-1]))
        pool = [{'name': n, 'http': f'http://user:pw@{n}:1'} for n in names]
        probe = ssp.Probe(pool, 'O', 'SECRET-COOKIE', 7, [f'/v/{i}' for i in range(9)],
                          lambda: next(seq), runners)
        counts = dict.fromkeys(names, 0)

        def fake(name, href):
            counts[name] += 1
            result = reply(name, counts[name])
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(probe, '_request', fake)
        return probe
    return _make


def ok(name, n):
    return 200, {}, IN


def test_sequential_visits_every_proxy_once_between_owner_requests(make):
    probe = make(ok, names='AOB')
    probe.run('sequential')
    assert [(r['stage'], r['proxy']) for r in probe.rows] == [
        ('baseline', 'O'), ('sequential', 'A'), ('sequential', 'B'), ('final', 'O')]
    assert probe.stop_reason == ''


def test_concurrent_steps_send_every_page(make):
    probe = make(ok)
    probe.run('concurrent')
    stages = [r['stage'] for r in probe.rows]
    assert stages.count('concurrent-2') == 4 and stages.count('concurrent-5') == 40
    assert probe.stop_reason == ''


def test_lost_session_stops_after_one_owner_confirmation(make):
    # Only the baseline is signed in: A's miss is confirmed by the owner's miss.
    probe = make(lambda name, n: (200, {}, IN if name == 'O' and n == 1 else ANON))
    probe.run('sequential')
    assert [(r['stage'], r['proxy']) for r in probe.rows] == [
        ('baseline', 'O'), ('sequential', 'A'), ('confirm', 'O')]
    assert 'session lost' in probe.stop_reason


def test_refusal_on_one_proxy_drops_it_and_goes_on(make):
    probe = make(lambda name, n: (200, {}, ANON if name == 'A' else IN))
    probe.run('concurrent')
    assert probe.dropped == {'A': 'anonymous'}
    assert sum(r['proxy'] == 'A' for r in probe.rows) == 1
    assert probe.stop_reason == ''


def test_no_long_solo_run_when_only_the_owner_is_left(make):
    # A is refused in the last step, so no later step is left to notice.
    probe = make(lambda name, n: (200, {}, ANON if name == 'A' and n > 3 else IN), names='OA')
    probe.run('concurrent')
    assert probe.dropped == {'A': 'anonymous'}
    assert probe.stop_reason == 'fewer than 2 usable proxies left'


def test_ban_page_stops_at_once(make):
    probe = make(lambda name, n: (403, {}, 'banned your access') if name == 'A' else ok(name, n))
    probe.run('sequential')
    assert probe.rows[-1]['outcome'] == 'ban_page' and probe.stop_reason


def test_challenges_on_three_proxies_stop(make):
    probe = make(lambda name, n: ok(name, n) if name == 'O' else (403, {}, CHALLENGE))
    probe.run('sequential')
    assert [r['proxy'] for r in probe.rows] == ['O', 'A', 'B', 'C']
    assert '3 proxies blocked' in probe.stop_reason


def test_missing_pages_are_not_blocks(make):
    probe = make(lambda name, n: ok(name, n) if name == 'O' or n > 1 else (404, {}, ''))
    probe.run('concurrent')
    assert probe.dropped == {} and probe.stop_reason == ''


def test_session_replaced_before_the_start_prevents_any_request(make):
    probe = make(ok, versions=(8,))
    probe.run('sequential')
    assert probe.rows == [] and 'version changed 7 -> 8' in probe.stop_reason


def test_confirmation_pushes_back_the_owners_next_request(make):
    probe = make(ok)
    sent = []
    real = probe._send
    probe._send = lambda *a: (sent.append(time.monotonic()), real(*a))[1]
    probe.visit('O', 'load', 0)
    real_wait = probe._stop.wait

    def wait(seconds):  # the confirmation goes out while the owner waits
        probe._stop.wait = real_wait
        probe.visit('O', 'confirm', 0)
        return real_wait(seconds)
    probe._stop.wait = wait
    probe.visit('O', 'load', 0.05)
    assert [r['stage'] for r in probe.rows] == ['load', 'confirm', 'load']
    assert sent[2] - sent[1] >= 0.05


def test_live_ingestion_prevents_any_request(make):
    probe = make(ok, runners=lambda: ['AdHocIngestion'])
    probe.run('concurrent')
    assert probe.rows == [] and 'real ingestion' in probe.stop_reason


def test_ingestion_starting_mid_run_stops(make, monkeypatch):
    monkeypatch.setattr(ssp, 'WATCH_EVERY', 0.01)
    monkeypatch.setattr(ssp, 'PACE', (0.05, 0.06))
    calls = itertools.count()
    probe = make(ok, runners=lambda: ['AdHocIngestion'] if next(calls) else [])
    probe.run('concurrent')
    assert 'real ingestion' in probe.stop_reason and len(probe.rows) < 40


def test_replaced_session_and_unreachable_coordinator_stop(make):
    probe = make(ok, versions=(7, 8))
    probe.run('sequential')
    assert 'version changed 7 -> 8' in probe.stop_reason

    def down():
        raise RuntimeError('http://secret')
    probe = make(ok, runners=down)
    probe.run('sequential')
    assert probe.rows == [] and probe.stop_reason == 'coordinator unreachable (RuntimeError)'


def test_output_has_no_cookie_proxy_address_or_error_text(make, capsys):
    probe = make(lambda name, n: RuntimeError('proxy http://user:pw@A:1 failed SECRET-COOKIE')
                 if name == 'A' else ok(name, n))
    probe.run('concurrent')
    print(ssp.summary(probe))
    out = capsys.readouterr().out
    assert probe.dropped == {'A': 'network_error'} and probe.stop_reason == ''
    assert not any(s in out for s in ('SECRET-COOKIE', 'user:pw', '@A:1'))


def test_request_always_sends_the_original_session_cookie(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get_all('Cookie'))
            self.send_response(302)
            self.send_header('Location', '/login')
            self.send_header('Set-Cookie', '_jdb_session=ROTATED; path=/')
            self.send_header('Set-Cookie', '__cf_bm=keep; path=/')
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(ssp, 'cfg', lambda k, d=None: f'http://127.0.0.1:{server.server_port}')
        probe = ssp.Probe([{'name': 'O'}], 'O', 'ORIGINAL', 1, ['/v/1'], lambda: 1, lambda: [])
        for _ in range(2):
            status, headers, html = probe._request('O', '/v/1')
            assert ssp.classify(status, headers, html) == 'login_wall'
    finally:
        server.shutdown()
        server.server_close()
    # The redirect is not followed, and Cloudflare's cookie survives the rotation.
    assert seen == [['_jdb_session=ORIGINAL'], ['_jdb_session=ORIGINAL; __cf_bm=keep']]


def test_main_refuses_plain_http_and_hides_coordinator_errors(monkeypatch):
    settings = {'BASE_URL': 'http://javdb.com'}
    monkeypatch.setattr(ssp, 'cfg', lambda k, d=None: settings.get(k, d))
    with pytest.raises(SystemExit, match='not https'):
        ssp.main(['--stage', 'sequential'])

    def down(self):
        raise ssp.LoginStateUnavailable('body: SECRET-COOKIE')
    settings.update(BASE_URL='https://javdb.com', PROXY_COORDINATOR_URL='https://x', PROXY_COORDINATOR_TOKEN='t')
    monkeypatch.setattr(ssp.LoginStateClient, 'get_state', down)
    with pytest.raises(SystemExit) as e:
        ssp.main(['--stage', 'sequential'])
    assert 'SECRET' not in str(e.value)
