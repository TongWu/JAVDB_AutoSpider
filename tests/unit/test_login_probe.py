"""Login probe: one login per proxy, cookie never reported (BFR-051)."""
import json

from apps.cli.ops import login_probe


def test_probe_reports_each_proxy_without_cookie(monkeypatch, capsys):
    pool = [{'name': 'A', 'http': 'http://a:1', 'https': 'http://a:1'},
            {'name': 'B', 'http': 'http://b:1', 'https': 'http://b:1'},
            {'name': 'C', 'http': 'http://c:1', 'https': 'http://c:1'}]
    cfgs = {'PROXY_POOL': pool, 'JAVDB_USERNAME': 'u', 'JAVDB_PASSWORD': 'p'}
    monkeypatch.setattr(login_probe, 'cfg', lambda k, d=None: cfgs.get(k, d))
    monkeypatch.setattr(login_probe, '_preflight', lambda proxies: {'status': 200, 'server': 'cloudflare'})
    seen = []

    def fake_login(user, pw, max_retries=None, proxies=None):
        seen.append(proxies['http'])
        return (proxies['http'] == 'http://a:1', 'SECRET-COOKIE', 'msg')

    monkeypatch.setattr('javdb.spider.auth.login.login_with_retry', fake_login)
    monkeypatch.setattr(login_probe.time, 'sleep', lambda s: None)
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)

    assert login_probe.main(['--only', 'A,C']) == 0
    out = capsys.readouterr().out
    assert 'SECRET-COOKIE' not in out
    rows = [json.loads(line) for line in out.splitlines()]
    assert [(r['proxy'], r['login_ok']) for r in rows] == [('A', True), ('C', False)]
    assert seen == ['http://a:1', 'http://c:1']
