"""Probe the JavDB login on every PROXY_POOL proxy (BFR-051).

Runs the real login flow (``login_with_retry``, 3 attempts) once per proxy and reports the
outcome, plus the status and Cloudflare headers of a plain GET of the login
page, so a Cloudflare block can be told apart from an origin-side rejection.
Read-only: the session cookie is discarded; nothing is written to config.py or
the GlobalLoginState DO.

  python3 -m apps.cli.ops.login_probe [--only NAME,NAME] [--delay 20]
"""

from __future__ import annotations

import argparse
import json
import os
import time

from javdb.infra.config import cfg


def _preflight(proxies: dict) -> dict:
    """GET the login page once; return status and the headers that identify a CF block."""
    from javdb.spider.auth.login import _create_handler

    handler = _create_handler()
    session = handler.curl_cffi_session if handler.use_curl_cffi and handler.curl_cffi_session else None
    if session is None:
        import requests
        session = requests.Session()
    url = cfg('BASE_URL', 'https://javdb.com').rstrip('/') + '/login'
    try:
        r = session.get(url, headers=handler.BROWSER_HEADERS, proxies=proxies, timeout=30)
    except Exception as e:  # noqa: BLE001 - a probe reports, it does not raise
        return {'status': None, 'error': str(e)[:200]}
    h = {k.lower(): v for k, v in r.headers.items()}
    return {'status': r.status_code, 'server': h.get('server', ''),
            'cf_mitigated': h.get('cf-mitigated', ''), 'cf_ray': bool(h.get('cf-ray'))}


def probe(pool: list, username: str, password: str, delay: float) -> list[dict]:
    from javdb.spider.auth.login import login_with_retry

    results = []
    for i, p in enumerate(pool):
        if i:
            time.sleep(delay)  # spread logins out so the account is not rate-flagged
        proxies = {k: p[k] for k in ('http', 'https') if p.get(k)}
        pre = _preflight(proxies)
        # 3 attempts: room for a captcha miss and the CF-clearance retry.
        ok, _cookie, msg = login_with_retry(username, password, max_retries=3, proxies=proxies)
        results.append({'proxy': p.get('name', f'#{i}'), 'login_ok': ok,
                        'message': msg, 'login_page': pre})
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--only', default='', help='Comma-separated proxy names to probe (default: all)')
    ap.add_argument('--delay', type=float, default=20.0, help='Seconds between proxies (default: 20)')
    args = ap.parse_args(argv)

    pool = list(cfg('PROXY_POOL', []) or [])
    if args.only:
        wanted = {n.strip() for n in args.only.split(',') if n.strip()}
        pool = [p for p in pool if p.get('name') in wanted]
    if not pool:
        raise SystemExit('No proxies to probe (PROXY_POOL empty or --only matched nothing)')

    results = probe(pool, cfg('JAVDB_USERNAME', ''), cfg('JAVDB_PASSWORD', ''), args.delay)
    for r in results:
        print(json.dumps(r, ensure_ascii=False))

    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as f:
            f.write('| Proxy | Login | Login page | Server | cf-mitigated | Message |\n|---|---|---|---|---|---|\n')
            for r in results:
                pre = r['login_page']
                f.write(f"| {r['proxy']} | {'✅' if r['login_ok'] else '❌'} | {pre.get('status')} "
                        f"| {pre.get('server', '')} | {pre.get('cf_mitigated', '')} "
                        f"| {r['message'].replace('|', '/')[:120]} |\n")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
