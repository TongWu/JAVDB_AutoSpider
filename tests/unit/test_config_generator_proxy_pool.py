"""ADR-065: config.py takes PROXY_POOL from the coordinator roster."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from javdb.infra import config_generator as cg

TOKEN = 'coordinator-token'
SECRET_POOL = [{'name': 'S', 'http': 'http://s:1', 'https': 'http://s:1'}]
ROSTER = [
    {'name': 'B', 'http': 'http://u:hunter2@b:1', 'https': 'http://u:hunter2@b:1', 'position': 1},
    {'name': 'A', 'http': 'http://a:1', 'https': 'http://a:2', 'position': 2},
]


def ok(proxies):
    return 200, json.dumps({'proxies': proxies, 'server_time': 1})


@pytest.fixture
def coordinator(monkeypatch):
    """A local coordinator that plays back ``responses`` and records requests."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            server = self.server
            server.seen.append((self.path, dict(self.headers)))
            status, body = server.responses[min(len(server.seen), len(server.responses)) - 1]
            self.send_response(status)
            if status in (301, 302):
                self.send_header('Location', body)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    server.seen, server.responses = [], [ok(ROSTER)]
    server.url = f'http://127.0.0.1:{server.server_port}'
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    for name in ('PROXY_POOL_JSON', 'PROXY_COORDINATOR_URL', 'PROXY_COORDINATOR_TOKEN'):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(f'VAR_{name}', raising=False)
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    monkeypatch.setenv('VAR_PROXY_COORDINATOR_URL', server.url)
    monkeypatch.setenv('VAR_PROXY_COORDINATOR_TOKEN', TOKEN)
    monkeypatch.setattr(cg.time, 'sleep', lambda s: None)
    yield server
    server.shutdown()
    server.server_close()


def run_main(monkeypatch, path, *flags):
    monkeypatch.setattr('sys.argv', ['config_generator', '--output', str(path), *flags])
    return cg.main()


def load_pool(path):
    scope = {}
    exec(path.read_text(encoding='utf-8'), scope)
    return scope['PROXY_POOL']


def test_secret_wins(coordinator, monkeypatch, capsys):
    monkeypatch.setenv('VAR_PROXY_POOL_JSON', json.dumps(SECRET_POOL))
    assert cg.resolve_proxy_pool('required') == SECRET_POOL
    assert coordinator.seen == []
    assert 'Proxy pool: 1 proxies from PROXY_POOL_JSON' in capsys.readouterr().out


def test_explicit_empty_list_means_no_proxies(coordinator, monkeypatch):
    monkeypatch.setenv('VAR_PROXY_POOL_JSON', '[]')
    assert cg.resolve_proxy_pool('required') == []
    assert coordinator.seen == []


@pytest.mark.parametrize('mode', ['required', 'optional'])
def test_no_coordinator_url_keeps_the_empty_pool(coordinator, monkeypatch, capsys, mode):
    monkeypatch.setenv('VAR_PROXY_COORDINATOR_URL', '')
    assert cg.resolve_proxy_pool(mode) == []
    assert coordinator.seen == []
    assert '::warning::' in capsys.readouterr().out


def test_no_flag_does_not_fetch(coordinator, monkeypatch, tmp_path):
    path = tmp_path / 'config.py'
    assert run_main(monkeypatch, path) == 0
    assert coordinator.seen == []
    assert path.read_text(encoding='utf-8') == cg.generate_config_content(False)


def test_fetches_the_roster(coordinator, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('VAR_PROXY_COORDINATOR_URL', coordinator.url + '/')
    path = tmp_path / 'config.py'
    assert run_main(monkeypatch, path, '--proxy-pool', 'required') == 0
    [(request_path, headers)] = coordinator.seen
    assert request_path == '/proxy_pool'
    assert headers['Authorization'] == f'Bearer {TOKEN}'
    assert headers['User-Agent'] == 'javdb-do-client/1.0'
    assert load_pool(path) == [
        {'name': 'B', 'http': 'http://u:hunter2@b:1', 'https': 'http://u:hunter2@b:1'},
        {'name': 'A', 'http': 'http://a:1', 'https': 'http://a:2'},
    ]
    out = capsys.readouterr().out
    assert 'Proxy pool: 2 proxies from the coordinator roster' in out
    assert 'hunter2' not in out


def test_blank_secret_counts_as_unset(coordinator, monkeypatch):
    monkeypatch.setenv('VAR_PROXY_POOL_JSON', ' \n')
    assert len(cg.resolve_proxy_pool('required')) == 2


def test_ignores_whitespace_around_the_coordinator_settings(coordinator, monkeypatch):
    monkeypatch.setenv('VAR_PROXY_COORDINATOR_URL', f' {coordinator.url}\n')
    monkeypatch.setenv('VAR_PROXY_COORDINATOR_TOKEN', f'{TOKEN}\n')
    assert len(cg.resolve_proxy_pool('required')) == 2


@pytest.mark.parametrize('url', ['http://coordinator.example', 'http://127.0.0.1.example', 'ftp://h'])
def test_sends_the_token_only_over_https(monkeypatch, url):
    # Loopback stays allowed for a local Worker; the other tests rely on it.
    monkeypatch.setattr(cg.urllib.request, 'build_opener', lambda *a: pytest.fail('connected'))
    with pytest.raises(cg.ProxyPoolError, match='https'):
        cg.fetch_proxy_pool(url, TOKEN)


@pytest.mark.parametrize('env, stops', [
    ({'SPIDER': 'false'}, False),
    ({'SPIDER': 'false', 'QBITTORRENT': 'false', 'PIKPAK': 'false'}, False),
    ({'SPIDER': 'true'}, True),
    ({'SPIDER': 'false', 'QBITTORRENT': 'true'}, True),
    ({'SPIDER': 'false', 'PIKPAK': 'true'}, True),
    ({}, True),
])
def test_required_stops_only_runs_that_use_a_proxy(coordinator, monkeypatch, env, stops):
    coordinator.responses = [(503, '')]
    for module in ('SPIDER', 'QBITTORRENT', 'PIKPAK'):
        monkeypatch.delenv(f'PROXY_{module}_ENABLED', raising=False)
        monkeypatch.delenv(f'VAR_PROXY_{module}_ENABLED', raising=False)
    monkeypatch.delenv('PROXY_MODULES_JSON', raising=False)
    monkeypatch.delenv('VAR_PROXY_MODULES_JSON', raising=False)
    for module, value in env.items():
        monkeypatch.setenv(f'VAR_PROXY_{module}_ENABLED', value)
    if stops:
        with pytest.raises(cg.ProxyPoolError):
            cg.resolve_proxy_pool('required')
    else:
        assert cg.resolve_proxy_pool('required') == []


def test_retries_temporary_errors(coordinator):
    coordinator.responses = [(503, ''), (429, ''), ok(ROSTER)]
    assert len(cg.fetch_proxy_pool(coordinator.url, TOKEN)) == 2
    assert len(coordinator.seen) == 3


@pytest.mark.parametrize('status', [401, 404])
def test_does_not_retry_permanent_errors(coordinator, status):
    coordinator.responses = [(status, '')]
    with pytest.raises(cg.ProxyPoolError, match=str(status)):
        cg.fetch_proxy_pool(coordinator.url, TOKEN)
    assert len(coordinator.seen) == 1


def test_never_sends_the_token_to_a_redirect_target(coordinator):
    coordinator.responses = [(302, coordinator.url + '/elsewhere'), ok(ROSTER)]
    with pytest.raises(cg.ProxyPoolError, match='302'):
        cg.fetch_proxy_pool(coordinator.url, TOKEN)
    assert len(coordinator.seen) == 1


FAILURES = {
    '503': [(503, 'hunter2')],
    '401': [(401, 'hunter2')],
    '404': [(404, 'hunter2')],
    'html': [(200, '<html>hunter2</html>')],
    'not_an_object': [(200, '["hunter2"]')],
    'no_proxies_key': [(200, '{"x": "hunter2"}')],
    'no_name': [ok([{'http': 'http://u:hunter2@h:1'}])],
    'no_http': [ok([{'name': 'hunter2'}])],
    'empty_roster': [ok([])],
    'unreachable': None,
    'no_token': None,
    'invalid_url': None,
    'unsendable_token': None,
    'unusable_host': None,
    'invalid_secret': None,
    'secret_not_a_list': None,
}


@pytest.mark.parametrize('mode', ['required', 'optional'])
@pytest.mark.parametrize('case', FAILURES)
def test_failures(coordinator, monkeypatch, tmp_path, capsys, case, mode):
    if FAILURES[case]:
        coordinator.responses = FAILURES[case]
    elif case == 'unreachable':
        monkeypatch.setenv('VAR_PROXY_COORDINATOR_URL', 'http://127.0.0.1:9')
    elif case == 'no_token':
        monkeypatch.setenv('VAR_PROXY_COORDINATOR_TOKEN', '')
    elif case == 'invalid_url':
        monkeypatch.setenv('VAR_PROXY_COORDINATOR_URL', 'not-a-url')
    elif case == 'unsendable_token':
        monkeypatch.setenv('VAR_PROXY_COORDINATOR_TOKEN', f'{TOKEN}\nx')
    elif case == 'unusable_host':
        monkeypatch.setenv('VAR_PROXY_COORDINATOR_URL', 'https://a..b')
    elif case == 'invalid_secret':
        monkeypatch.setenv('VAR_PROXY_POOL_JSON', '[{"http": "http://u:hunter2@h:1"')
    else:
        monkeypatch.setenv('VAR_PROXY_POOL_JSON', '{"http": "http://u:hunter2@h:1"}')

    path = tmp_path / 'config.py'
    path.write_text('PROXY_POOL = "old"\n', encoding='utf-8')
    code = run_main(monkeypatch, path, '--proxy-pool', mode)
    out = ''.join(capsys.readouterr())

    if mode == 'required':
        assert code == 1
        assert load_pool(path) == 'old'
        assert '::error::' in out
    else:
        assert code == 0
        assert load_pool(path) == []
        assert '::warning::' in out
    assert 'hunter2' not in out
    assert TOKEN not in out
    if 'secret' in case:
        assert 'PROXY_POOL_JSON' in out
        assert coordinator.seen == []


def test_empty_roster_says_how_to_run_without_proxies(coordinator):
    coordinator.responses = [ok([])]
    with pytest.raises(cg.ProxyPoolError, match=r'PROXY_POOL_JSON to \[\]'):
        cg.fetch_proxy_pool(coordinator.url, TOKEN)


MASK_POOL = [{
    'name': 'A',
    'http': 'http://u%2B:p%40ssword@1.2.3.4:7890',
    'https': 'http://u%2B:p%40ssword@1.2.3.4:7890',
}]


def test_masks_url_host_and_password(monkeypatch, capsys):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    cg.emit_proxy_masks(MASK_POOL)
    lines = capsys.readouterr().out.splitlines()
    # GitHub decodes %25 in a command, so "%" must be sent as "%25".
    assert sorted(lines) == sorted([
        '::add-mask::http://u%252B:p%2540ssword@1.2.3.4:7890',
        '::add-mask::1.2.3.4',
        '::add-mask:::p%2540ssword@',
        '::add-mask:::p@ssword@',
    ])


def test_masks_accept_incomplete_and_unusual_entries(monkeypatch, capsys):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    cg.emit_proxy_masks([
        None, 'text', {'name': 'x'}, {'http': None}, {'http': 'http://[broken'},
        {'https': 'http://[2001:db8::1]:1'}, {'http': '1.2.3.4:80'},
    ])
    assert capsys.readouterr().out.splitlines() == [
        '::add-mask::http://[broken',
        '::add-mask::http://[2001:db8::1]:1',
        '::add-mask::2001:db8::1',
        '::add-mask::1.2.3.4:80',
        '::add-mask::1.2.3.4',
    ]


def test_masks_the_host_as_written(monkeypatch, capsys):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    cg.emit_proxy_masks([{'http': 'http://u:p@Proxy.Example.com:1'}])
    lines = capsys.readouterr().out.splitlines()
    assert '::add-mask::Proxy.Example.com' in lines  # masks are case-sensitive
    assert '::add-mask::proxy.example.com' in lines


@pytest.mark.parametrize('password', ['true', 'main', 'pending', '2026-12-24', '20261224'])
def test_masks_do_not_hide_job_outputs(monkeypatch, capsys, password):
    # GitHub drops a job output that contains a masked value.
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    cg.emit_proxy_masks([{'http': f'http://user:{password}@main:1'}])
    masks = [line[len('::add-mask::'):] for line in capsys.readouterr().out.splitlines()]
    outputs = ['true', 'main', 'pending', 'success', '2026-12-24T16:37:12Z',
               '20261224T163712.123456Z-abcd-0001']
    assert not [(m, o) for m in masks for o in outputs if m in o]
    assert f':{password}@' in masks


@pytest.mark.parametrize('password', ['x%0Atrue%0Ay', 'x%0D%0Atrue%0D%0Ay'])
def test_masks_never_span_lines(monkeypatch, capsys, password):
    """GitHub masks each line of a multi-line value on its own, here 'true'."""
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    url = f'http://user:{password}@1.2.3.4:1'
    cg.emit_proxy_masks([{'http': url}])
    masks = capsys.readouterr().out.replace('%25', '%').splitlines()
    assert masks == [f'::add-mask::{v}' for v in (url, '1.2.3.4', f':{password}@')]


def test_no_masks_outside_github_actions(monkeypatch, capsys):
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    cg.emit_proxy_masks(MASK_POOL)
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('source', ['roster', 'secret'])
def test_masks_come_before_the_config_printout(coordinator, monkeypatch, tmp_path, capsys, source):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    if source == 'secret':
        monkeypatch.setenv('VAR_PROXY_POOL_JSON', json.dumps(ROSTER))
    assert run_main(monkeypatch, tmp_path / 'config.py', '--proxy-pool', 'required') == 0
    out = capsys.readouterr().out
    assert '::add-mask:::hunter2@' in out
    assert out.rindex('::add-mask::') < out.index('Config file contents')


def test_emit_masks_reads_an_existing_config(coordinator, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    path = tmp_path / 'config.py'
    path.write_text(cg.generate_config_content(True, MASK_POOL), encoding='utf-8')
    before = path.read_bytes()
    assert run_main(monkeypatch, path, '--emit-masks') == 0
    out = capsys.readouterr().out
    assert '::add-mask:::p@ssword@' in out
    assert all(line.startswith('::add-mask::') for line in out.splitlines())
    assert path.read_bytes() == before
    assert coordinator.seen == []

    path.write_text(cg.generate_config_content(True, []), encoding='utf-8')
    assert run_main(monkeypatch, path, '--emit-masks') == 0
    assert capsys.readouterr().out == ''


def test_restore_action_emits_masks_after_decrypting():
    root = Path(__file__).resolve().parents[2]
    action = yaml.safe_load(
        (root / '.github/actions/restore-encrypted-config/action.yml').read_text(encoding='utf-8'))
    script = '\n'.join(step.get('run', '') for step in action['runs']['steps'])
    command = 'python3 -m apps.cli.ops.config_generator --emit-masks'
    assert script.index('openssl enc') < script.index(command)
