"""Probe whether one JavDB session cookie works from several PROXY_POOL proxies.

Reads the cookie the coordinator already holds and sends it, unchanged, through
the pool: one proxy after another (``--stage sequential``) or from 2, then 5,
then all proxies at the daily pace (``--stage concurrent``).

Never logs in, never publishes or invalidates login state, never reports proxy
health. Gives way to real ingestion: it does not start while the runner registry
lists a live runner, and stops when one appears. Cookie, proxy addresses and raw exception text are never printed.

  python3 -m apps.cli.ops.session_share_probe --stage sequential
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from itertools import cycle
from pathlib import Path

from javdb.infra.config import cfg
from javdb.infra.request import RequestHandler
from javdb.proxy.coordinator.login_state_client import LoginStateClient, LoginStateUnavailable
from javdb.proxy.coordinator.runner_registry_client import RunnerRegistryClient
from javdb.spider.html_validators import is_cf_challenge_page, is_login_page

PACE = (28.0, 32.0)  # seconds between two requests of one proxy; daily averages ~28
WATCH_EVERY = 20.0  # seconds between two looks at the coordinator during a run
RETRY_WAIT = 5.0  # before asking the coordinator a second time
STEPS = ((2, 5), (5, 5), (None, 25))  # (proxies, pages each); None = the whole pool
MAX_BLOCKED_PROXIES = 3
MAX_ERRORS = 3
NOT_LOGGED_IN = ('anonymous', 'login_wall')
BLOCKED = ('cf_challenge', 'blocked')
OUTCOMES = ('logged_in', *NOT_LOGGED_IN, *BLOCKED, 'ban_page', 'network_error', 'other')


def classify(status: int, headers: dict, html: str) -> str:
    """Name what one response says about the session."""
    headers = {k.lower(): v for k, v in headers.items()}
    if RequestHandler.is_ban_page(html):
        return 'ban_page'
    if headers.get('cf-mitigated') == 'challenge' or is_cf_challenge_page(html):
        return 'cf_challenge'
    if status in (403, 429):
        return 'blocked'
    if 300 <= status < 400:
        return 'login_wall' if '/login' in headers.get('location', '') else 'other'
    if status != 200:
        return 'other'
    # First: a logout link settles it, whatever else the page says.
    if re.search(r'href="[^"]*/logout"', html):
        return 'logged_in'
    if is_login_page(html):
        return 'login_wall'
    return 'anonymous' if 'href="/login' in html else 'other'


def load_hrefs(reports: Path) -> list[str]:
    """Detail-page paths from the newest daily reports, without duplicates."""
    hrefs: dict[str, None] = {}
    for path in sorted(reports.glob('DailyReport/*/*/Javdb_TodayTitle_*.csv'), reverse=True)[:14]:
        with open(path, encoding='utf-8-sig', newline='') as f:
            hrefs.update((r['href'], None) for r in csv.DictReader(f)
                         if (r.get('href') or '').startswith('/v/'))
    return list(hrefs)


class Probe:
    def __init__(self, pool: list[dict], owner: str, cookie: str, version: int,
                 hrefs: list[str], get_version, get_runners):
        # Owner first, so every concurrency step includes it.
        self.pool = {p['name']: p for p in sorted(pool, key=lambda p: p['name'] != owner)}
        self.owner = owner
        self._cookie = cookie
        self._good_href = hrefs[0]
        self._hrefs = cycle(hrefs)
        self._get_version = get_version
        self._get_runners = get_runners
        self.version = version  # of the same snapshot as owner and cookie
        self.rows: list[dict] = []
        self.dropped: dict[str, str] = {}
        self.stop_reason = ''
        self._stop = threading.Event()
        self._done = threading.Event()
        self._gate = threading.RLock()  # held while a suspected loss is confirmed
        self._book = threading.RLock()  # guards rows, dropped, stop_reason, _hrefs
        self._locks = {n: threading.Lock() for n in self.pool}
        self._last = {n: float('-inf') for n in self.pool}
        self._sessions: dict = {}

    def stop(self, reason: str) -> None:
        with self._book:
            self.stop_reason = self.stop_reason or reason
        self._stop.set()

    def _request(self, name: str, href: str) -> tuple[int, dict, str]:
        session = self._sessions.get(name)
        if session is None:
            session = self._sessions[name] = RequestHandler().curl_cffi_session
        # As in production: a cookie the site sets goes out with the next request only,
        # and the session cookie is always the original one.
        jar = {k: v for k, v in session.cookies.items() if k != '_jdb_session'}
        session.cookies.clear()
        cookies = {'_jdb_session': self._cookie, **jar}
        proxy = self.pool[name]
        r = session.get(
            cfg('BASE_URL', 'https://javdb.com').rstrip('/') + href,
            headers={**RequestHandler.BROWSER_HEADERS,
                     'Cookie': '; '.join(f'{k}={v}' for k, v in cookies.items())},
            proxies={k: proxy[k] for k in ('http', 'https') if proxy.get(k)},
            timeout=30, allow_redirects=False,
        )
        return r.status_code, dict(r.headers), r.text

    def visit(self, name: str, stage: str, gap: float, href: str = '') -> str | None:
        """Send one paced request; record it and return its outcome (None once stopped)."""
        while True:
            self._stop.wait(max(0.0, self._last[name] + gap - time.monotonic()))
            with self._gate:
                pass
            if self._stop.is_set():
                return None
            with self._locks[name]:
                if time.monotonic() >= self._last[name] + gap:
                    return self._send(name, stage, href)
            # A confirmation used this proxy during the wait: wait again from there.

    def _send(self, name: str, stage: str, href: str) -> str:
        with self._book:
            href = href or next(self._hrefs)
        row = {'stage': stage, 'proxy': name, 'href': href, 'status': None, 'ed2k': 0}
        self._last[name] = started = time.monotonic()
        row['at'] = datetime.now(timezone.utc).strftime('%H:%M:%SZ')
        try:
            status, headers, html = self._request(name, href)
            row.update(status=status, outcome=classify(status, headers, html),
                       ed2k=html.count('href="ed2k://'))
        except Exception as e:  # noqa: BLE001 - the text can carry the proxy address
            row.update(outcome='network_error', error=type(e).__name__)
        row['ms'] = int((time.monotonic() - started) * 1000)
        with self._book:
            self.rows.append(row)
            print(json.dumps(row), flush=True)
        return row['outcome']

    def check(self, name: str, stage: str, gap: float) -> str | None:
        """Visit once and apply the stop rules."""
        outcome = self.visit(name, stage, gap)
        if outcome == 'ban_page':
            self.stop(f'ban page through {name}')
        elif outcome in BLOCKED:
            self._drop(name, outcome)
            with self._book:
                blocked = sum(v in BLOCKED for v in self.dropped.values())
            if blocked >= MAX_BLOCKED_PROXIES or name == self.owner:
                self.stop(f'{blocked} proxies blocked, last {name} ({outcome})')
        elif outcome in ('network_error', 'other'):
            with self._book:
                errors = sum(r['proxy'] == name and r['outcome'] in ('network_error', 'other')
                             for r in self.rows)
            if errors >= MAX_ERRORS:
                self._drop(name, outcome)
        elif outcome in NOT_LOGGED_IN:
            self._confirm(name, outcome)
        return outcome

    def _drop(self, name: str, why: str) -> None:
        with self._book:
            self.dropped[name] = why

    def _confirm(self, name: str, outcome: str) -> None:
        with self._gate:
            verdict = self.visit(self.owner, 'confirm', PACE[0], self._good_href)
            if verdict == 'logged_in':
                if name != self.owner:
                    self._drop(name, outcome)  # refused on this proxy only
            elif verdict in NOT_LOGGED_IN:
                self.stop(f'session lost: {outcome} through {name}, {verdict} through {self.owner}')
            elif verdict is not None:
                self.stop(f'{outcome} through {name}; {self.owner} could not confirm ({verdict})')

    def check_coordinator(self) -> None:
        """Stop when real ingestion is live, the session was replaced, or neither can be told."""
        for last_try in (False, True):
            try:
                runners, now = self._get_runners(), self._get_version()
                break
            except Exception as e:  # noqa: BLE001 - never run blind beside real ingestion
                if last_try:
                    self.stop(f'coordinator unreachable ({type(e).__name__})')
                    return
                time.sleep(RETRY_WAIT)
        if runners:
            self.stop(f'real ingestion is running: {", ".join(runners)}')
        elif now != self.version:
            self.stop(f'coordinator version changed {self.version} -> {now}')

    def _watch(self) -> None:
        while not self._done.wait(WATCH_EVERY):
            self.check_coordinator()

    def sequential(self) -> None:
        for name in list(self.pool)[1:]:
            self._stop.wait(random.uniform(*PACE))
            self.check(name, 'sequential', 0)
            if self._stop.is_set():
                return

    def _worker(self, name: str, stage: str, offset: float, pages: int) -> None:
        self._stop.wait(offset)
        for _ in range(pages):
            if self._stop.is_set() or name in self.dropped:
                return
            self.check(name, stage, random.uniform(*PACE))
            if len(self.pool) - len(self.dropped) < 2:
                self.stop('fewer than 2 usable proxies left')

    def concurrent(self) -> None:
        for size, pages in STEPS:
            names = [n for n in self.pool if n not in self.dropped][:size]
            threads = [threading.Thread(target=self._worker, args=(
                n, f'concurrent-{len(names)}', i * PACE[0] / len(names), pages))
                for i, n in enumerate(names)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            if self._stop.is_set():
                return

    def run(self, stage: str) -> None:
        self.check_coordinator()
        if self._stop.is_set():
            return
        threading.Thread(target=self._watch, daemon=True).start()
        try:
            if self.visit(self.owner, 'baseline', 0, self._good_href) != 'logged_in':
                self.stop('baseline through the owner proxy was not logged in')
                return
            getattr(self, stage)()
            if self.visit(self.owner, 'final', PACE[0], self._good_href) not in ('logged_in', None):
                self.stop('final request through the owner proxy was not logged in')
        finally:
            self._done.set()
            self.check_coordinator()


def summary(probe: Probe) -> str:
    lines = [f'Login-state version: {probe.version}, owner: {probe.owner}',
             f'Stopped: {probe.stop_reason or "no, ran to the end"}', '',
             '| Proxy | First | Last | ' + ' | '.join(OUTCOMES) + ' | ed2k pages | Dropped |',
             '|---' * (len(OUTCOMES) + 5) + '|']
    for name in probe.pool:
        rows = [r for r in probe.rows if r['proxy'] == name]
        n = Counter(r['outcome'] for r in rows)
        lines.append(f"| {name} | {rows[0]['at'] if rows else ''} | {rows[-1]['at'] if rows else ''} | "
                     + ' | '.join(str(n[o]) for o in OUTCOMES)
                     + f" | {sum(r['ed2k'] > 0 for r in rows)} | {probe.dropped.get(name, '')} |")
    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--stage', required=True, choices=('sequential', 'concurrent'))
    args = ap.parse_args(argv)

    if not cfg('BASE_URL', 'https://javdb.com').startswith('https://'):
        raise SystemExit('BASE_URL is not https; refusing to send the session cookie')
    url, token = cfg('PROXY_COORDINATOR_URL', ''), cfg('PROXY_COORDINATOR_TOKEN', '')
    client = LoginStateClient(base_url=url, token=token)
    try:
        state = client.get_state()
    except LoginStateUnavailable as e:  # its text can quote the response body
        raise SystemExit(f'Coordinator unreachable ({type(e).__name__})') from None
    pool = list(cfg('PROXY_POOL', []) or [])
    if not state.cookie or state.proxy_name not in {p.get('name') for p in pool}:
        raise SystemExit(f'No usable shared session (version {state.version}, '
                         f'owner {state.proxy_name}); this probe never logs in')
    hrefs = load_hrefs(Path('reports'))
    if not hrefs:
        raise SystemExit('No detail pages found in reports/DailyReport')

    registry = RunnerRegistryClient(base_url=url, token=token)
    probe = Probe(pool, state.proxy_name, state.cookie, state.version, hrefs,
                  lambda: client.get_state().version,
                  lambda: [r.workflow_name or 'unnamed runner'
                           for r in registry.get_active_runners().active_runners])
    try:
        probe.run(args.stage)
    finally:
        text = summary(probe)
        print(text)
        if path := os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(path, 'a', encoding='utf-8') as f:
                f.write(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
