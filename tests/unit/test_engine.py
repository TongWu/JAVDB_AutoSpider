"""Tests for javdb.spider.fetch.fetch_engine — FetchEngine, EngineWorker, WorkerContext."""

from __future__ import annotations

import os
import queue as queue_module
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import pytest

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, project_root)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_PROXY_POOL = [
    {'name': 'proxy-a', 'http': 'http://a:1', 'https': 'http://a:1'},
    {'name': 'proxy-b', 'http': 'http://b:1', 'https': 'http://b:1'},
]

def _make_ban_manager_stub():
    mgr = MagicMock()
    mgr.is_proxy_banned = MagicMock(return_value=False)
    return mgr


# Common decorator stack used by most tests that start the engine.
_engine_patches = lambda fn: (
    patch('javdb.spider.fetch.fetch_engine.RequestHandler', side_effect=_make_handler_stub)(
    patch('javdb.spider.fetch.fetch_engine.create_proxy_pool_from_config', return_value=MagicMock())(
    patch('javdb.spider.fetch.fetch_engine.get_ban_manager', return_value=_make_ban_manager_stub())(
    patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', _PROXY_POOL)(
    patch('javdb.spider.fetch.fetch_engine.LOGIN_PROXY_NAME', None)(
    fn)))))
)


@pytest.fixture(autouse=True)
def _reset_state():
    """Reset mutable state between tests."""
    import javdb.spider.runtime.state as st
    st.login_attempted = False
    st.refreshed_session_cookie = None
    st.logged_in_proxy_name = None
    st.login_attempts_per_proxy.clear()
    st.login_failures_per_proxy.clear()
    st.login_total_attempts = 0
    st.always_bypass_time = None
    st.parsed_links.clear()
    if hasattr(st, '_login_budget_deducted_proxies'):
        st._login_budget_deducted_proxies.clear()
    # Keep unit tests deterministic: disable cross-runner login DO plumbing
    # so login-required paths do not park indefinitely waiting on peers.
    st.global_login_state_client = None
    st.current_login_state_version = None
    yield


def _make_handler_stub(*_args, **_kwargs):
    handler = MagicMock()
    handler.get_page = MagicMock(return_value=None)
    handler.config = MagicMock()
    handler.config.javdb_session_cookie = None
    # Real RequestHandler exposes this as a bool; leaving it a MagicMock would
    # read as "site-wide CF challenge" and suppress the soft-ban path.
    handler.last_site_challenge = False
    return handler


def _patch_workers(engine, fetch_fn):
    """Replace _fetch_html and zero startup jitter on all workers."""
    for w in engine._workers:
        w._fetch_html = fetch_fn
        w._startup_jitter = 0.01


class TestStableProxyId:
    def test_url_fallback_matches_coordinator_host_port_hash(self):
        from javdb.proxy.coordinator.proxy_coordinator_client import _normalize_proxy_id
        from javdb.spider.fetch.fetch_engine import _stable_proxy_id

        expected = _normalize_proxy_id(None, fallback_seed="proxy.example.com:8080")

        assert _stable_proxy_id(
            {"http": "http://user:pass@Proxy.Example.com:8080/"},
            worker_id=1,
        ) == expected
        assert _stable_proxy_id(
            {"https": "https://other-creds@proxy.example.com:8080/path"},
            worker_id=2,
        ) == expected


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestEngineSimpleMode:

    @_engine_patches
    def test_submit_and_get_results(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine, EngineTask

        html_pages = {'https://javdb.com/v/a': '<html>A</html>'}

        def fake_parse(html, task):
            return {'title': 'A'} if html == '<html>A</html>' else None

        engine = FetchEngine.simple(
            parse_fn=fake_parse, use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf, _h=html_pages: _h.get(url))

        engine.submit('https://javdb.com/v/a', meta={'code': 'A'})
        engine.mark_done()

        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].success is True
        assert results[0].data == {'title': 'A'}
        assert results[0].task.meta == {'code': 'A'}

    def _run_pool(self, process_fn, urls, *, proxies, handler_cls=_make_handler_stub):
        """Run *urls* through an engine; return ``({url: result}, ban_mgr)``."""
        from javdb.spider.fetch.fetch_engine import FetchEngine

        ban_mgr = _make_ban_manager_stub()
        pool = [{'name': n, 'http': f'http://{n}:1', 'https': f'http://{n}:1'} for n in proxies]
        with patch('javdb.spider.fetch.fetch_engine.RequestHandler', side_effect=handler_cls), \
                patch('javdb.spider.fetch.fetch_engine.create_proxy_pool_from_config', return_value=MagicMock()), \
                patch('javdb.spider.fetch.fetch_engine.get_ban_manager', return_value=ban_mgr), \
                patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', pool), \
                patch('javdb.spider.fetch.fetch_engine.TripleWindowThrottle', return_value=MagicMock(**{'wait_if_needed.return_value': 0.0})), \
                patch('javdb.spider.fetch.fetch_engine.LOGIN_PROXY_NAME', None):
            engine = FetchEngine(
                process_fn=process_fn, use_cookie=False, sleep_min=0.01, sleep_max=0.02,
            )
            engine.start()
            for w in engine._workers:
                w._startup_jitter = 0.01
            for url in urls:
                engine.submit(url, entry_index=url)
            engine.mark_done()
            received = list(engine.results())
            orphaned = engine.shutdown()
            # One result per task: nothing extra, nothing handed back as undone.
            results = {r.task.url: r for r in received}
            assert sorted(r.task.url for r in received) == sorted(urls)
            assert ([r.error for r in engine.drain_remaining()], orphaned) == ([], [])
        return results, ban_mgr

    def test_proxy_failing_urls_others_fetch_is_soft_banned(self):
        """BFR-005: a proxy that is really bad must still be banned."""
        def process(ctx, task):
            if ctx.proxy_name == 'dead':
                return None
            time.sleep(0.05)
            return {'ok': True}

        urls = [f'https://javdb.com/v/{i}' for i in range(6)]
        results, ban_mgr = self._run_pool(process, urls, proxies=['dead', 'good'])

        ban_mgr.add_ban.assert_called_once()
        name, url, reason = ban_mgr.add_ban.call_args.args
        assert (name, url) == ('dead', 'http://dead:1')
        assert reason.endswith('consecutive None returns')
        assert all(r.success for r in results.values())

    def test_soft_ban_due_with_the_last_result_is_still_registered(self):
        """The proof can arrive with the last fetch, leaving no task to check on."""
        last = 'https://javdb.com/v/last'

        def process(ctx, task):
            if ctx.proxy_name == 'dead':
                return None
            # 'dead' already failed one URL that was fetched elsewhere, and
            # this result, the last one, is the second.
            dead = next(w for w in ctx._worker.all_workers if w.proxy_name == 'dead')
            dead._none_entries.update({'earlier', last})
            dead._mark_entry_completed('earlier')
            return {'ok': True}

        results, ban_mgr = self._run_pool(process, [last], proxies=['dead', 'good'])

        assert results[last].success
        ban_mgr.add_ban.assert_called_once()
        assert ban_mgr.add_ban.call_args.args[0] == 'dead'

    def test_urls_failing_on_every_proxy_ban_nobody(self):
        """BFR-055: a None shared by the whole pool is the URL's fault."""
        bad = [f'https://javdb.com/video_codes/bad{i}' for i in range(3)]
        good = [f'https://javdb.com/actors/good{i}' for i in range(3)]

        results, ban_mgr = self._run_pool(
            lambda _ctx, task: None if task.url in bad else {'ok': True},
            bad + good, proxies=['p1', 'p2', 'p3'],
        )

        ban_mgr.add_ban.assert_not_called()
        assert all(results[u].success for u in good)
        assert {results[u].error for u in bad} == {'all_proxies_failed'}

    def test_missing_pages_through_the_real_handler_ban_nobody(self):
        """BFR-055 end to end: the page behind both false-ban paths.

        javdb answers 404 (direct yields nothing) and the bypass service
        renders the small error page. Neither the soft-ban nor the handler's
        "CF bypass failed N times" ban may fire, and no ``cf`` event may reach
        the coordinator, whose Durable Object bans on those by itself.
        """
        from javdb.infra.request import RequestHandler

        bad = [f'https://javdb.com/video_codes/bad{i}' for i in range(3)]
        good = [f'https://javdb.com/actors/good{i}' for i in range(3)]
        cf_events, pool_bans, bypassed = [], [], []

        def handler_cls(*args, **kwargs):
            kwargs['on_cf_event'] = cf_events.append
            handler = RequestHandler(*args, **kwargs)
            handler.proxy_pool.ban_proxy = lambda *a: pool_bans.append(a)
            handler._get_proxies_config = lambda *_a: ({'https': 'http://p:1'}, True)
            handler._fetch_direct = lambda url, *_a, **_k: (
                (None, False, False) if url in bad else ('<html>' + 'x' * 20000, True, False)
            )
            handler.config.between_attempt_sleep = None
            handler.config.fallback_cooldown = 0

            def bypass(url, *_a, **_k):
                bypassed.append(url)
                return '<html>' + 'x' * 1987, True, False

            handler._fetch_with_cf_bypass = bypass
            return handler

        def process(ctx, task):
            html = ctx.fetch_html(task.url) or ctx.fetch_html(task.url, use_cf=True)
            return {'ok': True} if html else None

        results, ban_mgr = self._run_pool(
            process, bad + good, proxies=['p1', 'p2'], handler_cls=handler_cls,
        )

        ban_mgr.add_ban.assert_not_called()
        assert (pool_bans, cf_events) == ([], [])
        assert sorted(bypassed) == sorted(bad * 4)  # initial + retry, on both proxies
        assert all(results[u].success for u in good)
        assert {results[u].error for u in bad} == {'all_proxies_failed'}

    @pytest.mark.parametrize('entry', ['simple', 'ctx.fetch'])
    def test_missing_page_is_answered_by_one_proxy(self, entry):
        """A 404 is final: no bypass, no other proxy, no soft-ban evidence."""
        from javdb.spider.fetch.fetch_engine import FetchEngine

        bad = [f'https://javdb.com/video_codes/bad{i}' for i in range(4)]
        good = [f'https://javdb.com/actors/good{i}' for i in range(4)]
        asked = []

        def handler_cls(*args, **kwargs):
            handler = _make_handler_stub()

            def get_page(url, **kw):
                asked.append((url, kw['use_cf_bypass']))
                handler.last_page_missing = url in bad
                return None if url in bad else '<html>ok</html>'

            handler.get_page.side_effect = get_page
            return handler

        if entry == 'simple':
            process = FetchEngine.simple(lambda html, task: {'ok': True})._backend._process_fn
        else:
            def process(ctx, task):
                return {'ok': True} if ctx.fetch(task.url) else None

        results, ban_mgr = self._run_pool(
            process, bad + good, proxies=['p1', 'p2', 'p3'], handler_cls=handler_cls,
        )

        assert sorted(asked) == sorted((u, False) for u in bad + good)
        assert {results[u].error for u in bad} == {'page not found (404)'}
        assert all(results[u].success for u in good)
        ban_mgr.add_ban.assert_not_called()

    def test_404_elsewhere_is_no_evidence_against_a_proxy_that_timed_out(self):
        """A 404 ends the task, but no proxy fetched the page."""
        def process(ctx, task):
            if ctx.proxy_name == 'slow':
                return None
            # Whichever thread was faster, 'slow' had already failed this URL.
            slow = next(w for w in ctx._worker.all_workers if w.proxy_name == 'slow')
            slow._none_entries.add(task.entry_index)
            ctx._worker._handler.last_page_missing = True
            return None

        urls = [f'https://javdb.com/v/{i}' for i in range(6)]
        results, ban_mgr = self._run_pool(process, urls, proxies=['slow', 'good'])

        assert {r.error for r in results.values()} == {'page not found (404)'}
        ban_mgr.add_ban.assert_not_called()

    @pytest.mark.parametrize('then', ['none', 'exhausted', 'banned', 'login', 'error'])
    def test_404_found_by_a_speculative_task_is_final(self, then):
        from javdb.infra.request import ProxyBannedError, ProxyExhaustedError
        from javdb.spider.fetch.fetch_engine import LoginRequired

        outcome = {
            'exhausted': ProxyExhaustedError('p', 'cooldown'),
            'banned': ProxyBannedError('p', 'banned'),
            'login': LoginRequired(),
            'error': RuntimeError('boom'),
        }.get(then)

        def process(ctx, task):
            if task._speculative:
                ctx._worker._handler.last_page_missing = True
            else:
                deadline = time.monotonic() + 10
                while not ctx._worker._is_entry_completed(task.entry_index):
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                if outcome is not None:
                    raise outcome
            return None

        url = 'https://javdb.com/v/x'
        with patch('javdb.spider.fetch.fetch_engine.LoginCoordinator.handle_login_required') as login:
            results, ban_mgr = self._run_pool(process, [url], proxies=['p1', 'p2'])

        assert results[url].error == 'page not found (404)'
        ban_mgr.add_ban.assert_not_called()
        login.assert_not_called()

    def test_missing_flag_does_not_leak_into_the_next_task(self):
        """A task that never fetched must not inherit the last task's 404."""
        def handler_cls(*args, **kwargs):
            handler = _make_handler_stub()
            handler.last_page_missing = True
            return handler

        results, _ = self._run_pool(
            lambda ctx, task: None, ['https://javdb.com/a'], proxies=['p1'],
            handler_cls=handler_cls,
        )
        assert results['https://javdb.com/a'].error == 'all_proxies_failed'

    def test_success_resets_the_handlers_bypass_failure_streak(self):
        """The bypass-failure count spans direct successes unless reset."""
        handlers = []

        def handler_cls(*args, **kwargs):
            handlers.append(_make_handler_stub())
            return handlers[-1]

        self._run_pool(
            lambda _ctx, _task: {'ok': True}, ['https://javdb.com/v/1'],
            proxies=['p1'], handler_cls=handler_cls,
        )
        handlers[0].reset_cf_bypass_state.assert_called_once_with()

    def test_site_wide_cf_challenge_does_not_soft_ban_worker(self):
        """BFR-024: a challenge every proxy sees must not burn the pool.

        Same shape as the soft-ban test above, except the handler reports the
        failure as a site-wide Cloudflare challenge — no ban, and the task
        ends as all_proxies_failed once the pool is exhausted.
        """
        from javdb.spider.fetch.fetch_engine import FetchEngine

        ban_mgr = _make_ban_manager_stub()

        def _challenged_handler_stub(*args, **kwargs):
            handler = _make_handler_stub(*args, **kwargs)
            handler.last_site_challenge = True
            return handler

        with patch('javdb.spider.fetch.fetch_engine.RequestHandler', side_effect=_challenged_handler_stub), \
                patch('javdb.spider.fetch.fetch_engine.create_proxy_pool_from_config', return_value=MagicMock()), \
                patch('javdb.spider.fetch.fetch_engine.get_ban_manager', return_value=ban_mgr), \
                patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', [
                    {'name': 'proxy-a', 'http': 'http://a:1', 'https': 'http://a:1'},
                ]), \
                patch('javdb.spider.fetch.fetch_engine.LOGIN_PROXY_NAME', None):
            engine = FetchEngine(
                process_fn=lambda _ctx, _task: None,
                use_cookie=False,
                sleep_min=0.01,
                sleep_max=0.02,
            )
            engine.start()
            _patch_workers(engine, lambda url, _cf: '<html></html>')

            engine.submit('https://javdb.com/v/none-1', entry_index='none-1')
            engine.submit('https://javdb.com/v/none-2', entry_index='none-2')
            engine.mark_done()
            results = list(engine.results())
            engine.shutdown()

        ban_mgr.add_ban.assert_not_called()
        assert results
        assert all(result.error == 'all_proxies_failed' for result in results)

    @_engine_patches
    def test_parse_failure_retries_on_other_proxy(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine, EngineTask

        engine = FetchEngine.simple(
            parse_fn=lambda html, task: None,
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: '<html></html>')

        engine.submit('https://javdb.com/v/x', entry_index='1/1')
        engine.mark_done()

        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].success is False
        assert results[0].error == 'all_proxies_failed'

    @_engine_patches
    def test_multiple_tasks(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine, EngineTask

        engine = FetchEngine.simple(
            parse_fn=lambda html, task: {'code': task.meta.get('code')},
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: f'<html>{url}</html>')

        for i in range(5):
            engine.submit(f'https://javdb.com/v/{i}', meta={'code': f'C-{i}'})
        engine.mark_done()

        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 5
        assert all(r.success for r in results)
        assert {r.data['code'] for r in results} == {f'C-{i}' for i in range(5)}


class TestEngineAdvancedMode:

    @_engine_patches
    def test_ctx_fetch_returns_html(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine, WorkerContext, EngineTask

        def process(ctx, task):
            html = ctx.fetch(task.url)
            return {'len': len(html)} if html else None

        engine = FetchEngine(
            process_fn=process, use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: '<html>ok</html>')

        engine.submit('https://javdb.com/v/1')
        engine.mark_done()
        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].success is True
        assert results[0].data == {'len': len('<html>ok</html>')}

    def test_engine_worker_uses_runtime_proxy_coordinator(self):
        import javdb.spider.runtime.state as st
        from javdb.spider.fetch.fetch_engine import FetchEngine
        from javdb.spider.runtime.context import SpiderRuntime

        runtime = SpiderRuntime()
        runtime.services.proxy_coordinator = MagicMock()
        handlers = []

        class CapturingHandler:
            def __init__(self, **kwargs):
                self.config = MagicMock()
                self.config.javdb_session_cookie = None
                self.get_page = MagicMock(return_value=None)
                self._on_cf_event = kwargs["on_cf_event"]
                handlers.append(self)

        with patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', _PROXY_POOL), \
                patch('javdb.spider.fetch.fetch_engine.LOGIN_PROXY_NAME', None), \
                patch('javdb.spider.fetch.fetch_engine.RequestHandler', CapturingHandler), \
                patch('javdb.spider.fetch.fetch_engine.create_proxy_pool_from_config', return_value=MagicMock()), \
                patch(
                    'javdb.spider.fetch.fetch_engine.get_ban_manager',
                    return_value=_make_ban_manager_stub(),
                ):
            st.bind_active_runtime(runtime)
            try:
                engine = FetchEngine(
                    process_fn=lambda ctx, task: {"ok": True},
                    use_cookie=False,
                    sleep_min=0.01,
                    sleep_max=0.02,
                )
                engine.start()
            finally:
                st.clear_active_runtime(runtime)

            worker = engine._workers[0]
            engine.shutdown()

        assert worker._sleep_mgr._coordinator is runtime.services.proxy_coordinator
        handlers[0]._on_cf_event("ignored")
        runtime.services.proxy_coordinator.report_async.assert_called_with("proxy-a", "cf")

    def test_fetch_fallback_login_uses_active_runtime_proxy_pool(self, monkeypatch):
        import javdb.spider.fetch.fallback as fallback
        import javdb.spider.runtime.state as st
        from javdb.spider.runtime.context import SpiderRuntime

        class RuntimeProxyPool:
            def get_current_proxy(self):
                return {"http": "http://runtime:1", "https": "http://runtime:1"}

            def get_current_proxy_name(self):
                return "runtime-proxy"

        observed = {}
        runtime = SpiderRuntime()
        runtime.services.proxy_pool = RuntimeProxyPool()
        st.global_proxy_pool = None

        def fake_attempt_login_refresh(**kwargs):
            observed.update(kwargs)
            return False, None, None

        monkeypatch.setattr(fallback, "attempt_login_refresh", fake_attempt_login_refresh)

        st.bind_active_runtime(runtime)
        try:
            fallback._login_refresh_for_spider(True)
        finally:
            st.clear_active_runtime(runtime)

        assert observed["explicit_proxy_name"] == "runtime-proxy"
        assert observed["explicit_proxies"] == {
            "http": "http://runtime:1",
            "https": "http://runtime:1",
        }


def _mock_attempt_login(explicit_proxies=None, explicit_proxy_name=None,
                        *, spider_uses_proxy=True):
    """Mock login that always fails but correctly increments state counters."""
    import javdb.spider.runtime.state as st
    st.login_total_attempts += 1
    if explicit_proxy_name:
        st.login_attempts_per_proxy[explicit_proxy_name] = (
            st.login_attempts_per_proxy.get(explicit_proxy_name, 0) + 1
        )
    return False, None, None


class TestEngineLoginDetection:

    @patch('javdb.spider.fetch.login_coordinator.attempt_login_refresh', side_effect=_mock_attempt_login)
    @patch('javdb.spider.fetch.fetch_engine.is_login_page', return_value=True)
    @_engine_patches
    def test_login_page_triggers_coordinator(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine
        from javdb.spider.fetch.login_coordinator import requeue_front

        engine = FetchEngine.simple(
            parse_fn=lambda html, task: {'ok': True},
            use_cookie=True,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: '<html>login</html>')

        def _fast_handle_login_required(_coord, worker, task, *_args, task_queue, **_kwargs):
            # Keep this test focused on "login page routes into coordinator".
            # Full coordinator retry state-machine has dedicated tests.
            task.failed_proxies.add(worker.proxy_name)
            requeue_front(task_queue, task)

        with patch(
            'javdb.spider.fetch.fetch_engine.LoginCoordinator.handle_login_required',
            autospec=True,
            side_effect=_fast_handle_login_required,
        ) as mock_handle_login_required:
            engine.submit('https://javdb.com/v/login')
            engine.mark_done()
            results = list(engine.results())

        engine.shutdown()

        assert mock_handle_login_required.call_count >= 1
        assert len(results) == 1
        assert results[0].success is False


class TestEngineCFBypassFallback:

    @patch('javdb.spider.fetch.fetch_engine.is_login_page', return_value=False)
    @_engine_patches
    def test_cf_fallback_on_direct_failure(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine

        call_log = []

        def fake_parse(html, task):
            call_log.append(html)
            return {'ok': True}

        engine = FetchEngine.simple(
            parse_fn=fake_parse, use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()

        def fetch_direct_fail(url, use_cf):
            return '<html>cf</html>' if use_cf else None

        _patch_workers(engine, fetch_direct_fail)

        engine.submit('https://javdb.com/v/cf')
        engine.mark_done()
        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].success is True
        assert '<html>cf</html>' in call_log


class TestEngineShutdown:

    @_engine_patches
    def test_shutdown_returns_orphans(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine

        engine = FetchEngine(
            process_fn=lambda ctx, task: time.sleep(10) or {'ok': True},
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()

        for i in range(10):
            engine.submit(f'https://javdb.com/v/{i}')

        time.sleep(0.5)
        orphaned = engine.shutdown(timeout=2)
        assert len(orphaned) > 0

    @_engine_patches
    def test_pending_counter(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine

        engine = FetchEngine(
            process_fn=lambda ctx, task: {'ok': True},
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: '<html></html>')

        engine.submit('https://javdb.com/v/1')
        engine.submit('https://javdb.com/v/2')
        engine.mark_done()

        results = list(engine.results())
        engine.shutdown()

        assert engine.pending == 0
        assert len(results) == 2


class TestEngineSubmitTask:

    @_engine_patches
    def test_submit_task(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import FetchEngine, EngineTask

        engine = FetchEngine(
            process_fn=lambda ctx, task: task.meta,
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: '<html></html>')

        task = EngineTask(url='https://javdb.com/v/1', entry_index='1/1', meta={'custom': 'data'})
        engine.submit_task(task)
        engine.mark_done()
        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].data == {'custom': 'data'}
        assert results[0].task.entry_index == '1/1'


class TestEngineNoProxyPool:

    @patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', [])
    def test_start_raises_without_proxies(self):
        from javdb.spider.fetch.fetch_engine import FetchEngine
        engine = FetchEngine(process_fn=lambda ctx, t: None, use_cookie=False)
        with pytest.raises(RuntimeError, match="PROXY_POOL"):
            engine.start()

    @patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', [])
    def test_parallel_backend_start_raises_without_proxies(self):
        from javdb.spider.fetch.fetch_engine import ParallelFetchBackend

        backend = ParallelFetchBackend(
            process_fn=lambda ctx, t: None,
            use_cookie=False,
        )
        with pytest.raises(RuntimeError, match="PROXY_POOL"):
            backend.start()


class TestEngineMarkDoneGuard:

    @patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', _PROXY_POOL)
    def test_submit_after_done_raises(self):
        from javdb.spider.fetch.fetch_engine import FetchEngine
        engine = FetchEngine(process_fn=lambda ctx, t: None, use_cookie=False)
        engine.mark_done()
        with pytest.raises(RuntimeError, match="mark_done"):
            engine.submit('https://javdb.com/v/1')


class TestEngineProxyBanned:

    @_engine_patches
    def test_proxy_banned_stops_worker(self, *_mocks):
        """ProxyBannedError should stop the worker and produce a failure result."""
        from javdb.spider.fetch.fetch_engine import FetchEngine, EngineTask
        from javdb.infra.request import ProxyBannedError

        engine = FetchEngine.simple(
            parse_fn=lambda html, task: {'ok': True},
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()

        def _raise_ban(url, _cf):
            raise ProxyBannedError('test-proxy', 'ban page detected')

        _patch_workers(engine, _raise_ban)

        engine.submit('https://javdb.com/v/ban', entry_index='1/1')
        engine.mark_done()

        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].success is False
        assert results[0].error == 'all_proxies_banned'


class TestParallelBackendCompatibility:

    @_engine_patches
    def test_parallel_backend_matches_fetch_engine_results(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import (
            EngineTask,
            FetchEngine,
            ParallelFetchBackend,
        )

        def fake_parse(html, task):
            return {'code': task.meta['code'], 'html': html}

        backend = ParallelFetchBackend.simple(
            parse_fn=fake_parse,
            use_cookie=False,
            sleep_min=0.01,
            sleep_max=0.02,
        )
        backend.start()
        _patch_workers(backend, lambda url, _cf: f'<html>{url}</html>')
        backend.submit_task(
            EngineTask(
                url='https://javdb.com/v/backend',
                entry_index='1/1',
                meta={'code': 'BACKEND'},
            )
        )
        backend.mark_done()
        backend_results = list(backend.results())
        backend.shutdown()

        engine = FetchEngine.simple(
            parse_fn=fake_parse,
            use_cookie=False,
            sleep_min=0.01,
            sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: f'<html>{url}</html>')
        engine.submit_task(
            EngineTask(
                url='https://javdb.com/v/backend',
                entry_index='1/1',
                meta={'code': 'BACKEND'},
            )
        )
        engine.mark_done()
        engine_results = list(engine.results())
        engine.shutdown()

        assert [(r.success, r.data, r.task.meta) for r in backend_results] == [
            (r.success, r.data, r.task.meta) for r in engine_results
        ]


# ---------------------------------------------------------------------------
# HOL blocking improvements – queue pressure
# ---------------------------------------------------------------------------


class TestQueuePressure:
    """Plan B: _simple_process skips CF fallback under low queue pressure."""

    @patch('javdb.spider.fetch.fetch_engine.is_login_page', return_value=False)
    @patch('javdb.spider.fetch.fetch_engine.RequestHandler', side_effect=_make_handler_stub)
    @patch('javdb.spider.fetch.fetch_engine.create_proxy_pool_from_config', return_value=MagicMock())
    @patch('javdb.spider.fetch.fetch_engine.get_ban_manager', return_value=_make_ban_manager_stub())
    @patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', [
        {'name': 'proxy-a', 'http': 'http://a:1', 'https': 'http://a:1'},
        {'name': 'proxy-b', 'http': 'http://b:1', 'https': 'http://b:1'},
        {'name': 'proxy-c', 'http': 'http://c:1', 'https': 'http://c:1'},
    ])
    @patch('javdb.spider.fetch.fetch_engine.LOGIN_PROXY_NAME', None)
    def test_low_pressure_skips_cf_fallback(self, *_mocks):
        """With 3 workers (active > 2) and a nearly-empty queue, pressure
        is 'low'.  The first proxies should skip CF fallback and re-queue;
        the task should still complete via CF on the tail attempt once
        enough proxies have failed via direct path."""
        from javdb.spider.fetch.fetch_engine import FetchEngine

        cf_calls = []

        def fetch_fn(url, use_cf):
            if use_cf:
                cf_calls.append(url)
                return '<html>cf</html>'
            return None  # direct always fails

        engine = FetchEngine.simple(
            parse_fn=lambda html, task: {'ok': True},
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, fetch_fn)

        engine.submit('https://javdb.com/v/pressure', entry_index='p-1')
        engine.mark_done()
        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].success is True
        # CF should eventually be tried (tail-task fallback), but fewer
        # times than the total number of workers (early workers skipped it).
        assert len(cf_calls) >= 1


class TestQueuePressureProperty:
    """Unit-level test for _queue_pressure without starting full engine."""

    @staticmethod
    def _make_worker_stub(qsize, active_workers):
        """Create a minimal namespace for _queue_pressure testing."""
        class _Stub:
            task_queue = MagicMock()
            _active_workers = active_workers
        _Stub.task_queue.qsize.return_value = qsize
        return _Stub()

    def test_low_when_queue_empty_and_many_workers(self):
        from javdb.spider.fetch.fetch_engine import _EngineWorker
        w = self._make_worker_stub(qsize=0, active_workers=5)
        assert _EngineWorker._queue_pressure.fget(w) == 'low'

    def test_normal_when_queue_has_items(self):
        from javdb.spider.fetch.fetch_engine import _EngineWorker
        w = self._make_worker_stub(qsize=5, active_workers=5)
        assert _EngineWorker._queue_pressure.fget(w) == 'normal'

    def test_normal_when_few_workers(self):
        from javdb.spider.fetch.fetch_engine import _EngineWorker
        w = self._make_worker_stub(qsize=0, active_workers=2)
        assert _EngineWorker._queue_pressure.fget(w) == 'normal'


# ---------------------------------------------------------------------------
# HOL blocking improvements – task time budget
# ---------------------------------------------------------------------------


class TestTaskTimeBudget:
    """Plan A: task-level deadline prevents unbounded processing."""

    @_engine_patches
    def test_task_timeout_triggers_requeue(self, *_mocks):
        """A task that exceeds its time budget should be detected as
        expired and re-queued; a subsequent attempt should succeed."""
        from javdb.spider.fetch.fetch_engine import FetchEngine

        call_count = {'n': 0}
        observed_expired = {'v': False}

        def slow_process(ctx, task):
            call_count['n'] += 1
            if call_count['n'] == 1:
                time.sleep(0.3)  # exceed the 0.2s timeout
                observed_expired['v'] = ctx.is_expired
                return None  # expired — triggers re-queue
            return {'ok': True}

        engine = FetchEngine(
            process_fn=slow_process,
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
            task_timeout=0.2,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: '<html></html>')

        engine.submit('https://javdb.com/v/slow', entry_index='slow-1')
        engine.mark_done()
        results = list(engine.results())
        engine.shutdown()

        assert observed_expired['v'], "first call should have observed an expired deadline"
        assert call_count['n'] >= 2, "task should have been retried after expiry"
        assert len(results) == 1
        assert results[0].success is True

    @_engine_patches
    def test_zero_timeout_means_no_limit(self, *_mocks):
        """task_timeout=0 should not set any deadline."""
        from javdb.spider.fetch.fetch_engine import FetchEngine

        engine = FetchEngine(
            process_fn=lambda ctx, task: {'ok': True},
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
            task_timeout=0,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: '<html></html>')

        engine.submit('https://javdb.com/v/x')
        engine.mark_done()
        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].success is True

    def test_engine_task_deadline_field(self):
        """EngineTask should have a _deadline field defaulting to None."""
        from javdb.spider.fetch.fetch_engine import EngineTask
        t = EngineTask(url='https://example.com')
        assert t._deadline is None
        assert t._speculative is False


# ---------------------------------------------------------------------------
# HOL blocking improvements – CF fallback deadline in RequestHandler
# ---------------------------------------------------------------------------


class TestRequestHandlerDeadline:
    """Plan D: deadline-aware pausing in RequestHandler."""

    def test_pause_skipped_when_deadline_exceeded(self):
        from javdb.infra.request import (
            RequestHandler, RequestConfig,
        )
        config = RequestConfig(task_deadline=time.monotonic() - 1.0)
        handler = RequestHandler(config=config)
        start = time.monotonic()
        handler._pause_between_attempts(legacy_seconds=5.0)
        elapsed = time.monotonic() - start
        assert elapsed < 1.0

    def test_pause_truncated_to_remaining_budget(self):
        from javdb.infra.request import (
            RequestHandler, RequestConfig,
        )
        config = RequestConfig(task_deadline=time.monotonic() + 0.1)
        handler = RequestHandler(config=config)
        start = time.monotonic()
        handler._pause_between_attempts(legacy_seconds=5.0)
        elapsed = time.monotonic() - start
        assert elapsed < 0.5

    def test_is_deadline_exceeded_false_when_no_deadline(self):
        from javdb.infra.request import (
            RequestHandler, RequestConfig,
        )
        handler = RequestHandler(config=RequestConfig())
        assert handler._is_deadline_exceeded() is False

    def test_is_deadline_exceeded_true_when_past(self):
        from javdb.infra.request import (
            RequestHandler, RequestConfig,
        )
        config = RequestConfig(task_deadline=time.monotonic() - 1.0)
        handler = RequestHandler(config=config)
        assert handler._is_deadline_exceeded() is True


# ---------------------------------------------------------------------------
# HOL blocking improvements – speculative execution
# ---------------------------------------------------------------------------


class TestSpeculativeExecution:
    """Plan C: idle workers speculatively race on in-flight tasks."""

    @_engine_patches
    def test_speculative_worker_produces_result(self, *_mocks):
        """When one worker is slow and another is idle, the idle worker
        should speculatively attempt the same task.

        The slow worker must hold the task longer than the
        ``task_queue.get(timeout=2.0)`` poll so the idle worker's
        ``_try_speculative_task()`` fires before the task is completed
        or re-queued.
        """
        from javdb.spider.fetch.fetch_engine import FetchEngine

        attempt_count = {'n': 0}

        def flaky_process(ctx, task):
            attempt_count['n'] += 1
            if attempt_count['n'] == 1:
                time.sleep(2.5)  # longer than queue poll timeout (2.0s)
                return None
            return {'ok': True}

        engine = FetchEngine(
            process_fn=flaky_process,
            use_cookie=False,
            sleep_min=0.01, sleep_max=0.02,
        )
        engine.start()
        _patch_workers(engine, lambda url, _cf: '<html></html>')

        engine.submit('https://javdb.com/v/spec', entry_index='spec-1')
        engine.mark_done()
        results = list(engine.results())
        engine.shutdown()

        assert len(results) == 1
        assert results[0].success is True

    def test_speculative_flag_on_task(self):
        from javdb.spider.fetch.fetch_engine import EngineTask
        t = EngineTask(url='https://example.com', _speculative=True)
        assert t._speculative is True

    def test_mark_entry_completed_atomicity(self):
        """Only the first caller to mark_entry_completed should get True."""
        from javdb.spider.fetch.fetch_engine import _EngineWorker

        worker = MagicMock(spec=_EngineWorker)
        completed = set()
        lock = threading.Lock()
        worker._completed_entries = completed
        worker._completed_lock = lock

        assert _EngineWorker._mark_entry_completed(worker, 'entry-1') is True
        assert _EngineWorker._mark_entry_completed(worker, 'entry-1') is False
        assert 'entry-1' in completed

    def test_mark_entry_completed_empty_index(self):
        """Empty entry_index should always return True (no dedup)."""
        from javdb.spider.fetch.fetch_engine import _EngineWorker

        worker = MagicMock(spec=_EngineWorker)
        worker._completed_entries = set()
        worker._completed_lock = threading.Lock()

        assert _EngineWorker._mark_entry_completed(worker, '') is True
        assert _EngineWorker._mark_entry_completed(worker, '') is True


# ---------------------------------------------------------------------------
# Login verification + login budget reduction
# ---------------------------------------------------------------------------


class TestVerifyLoginViaFixedPages:
    """``verify_login_via_fixed_pages`` correctly gates a fresh login."""

    def test_returns_true_when_no_urls_configured(self):
        from javdb.spider.fetch.session import (
            verify_login_via_fixed_pages,
        )
        handler = MagicMock()
        assert verify_login_via_fixed_pages(handler, 'p1', urls=[]) is True
        handler.get_page.assert_not_called()

    def test_returns_true_when_all_urls_pass(self):
        from javdb.spider.fetch import session as session_mod

        handler = MagicMock()
        handler.get_page.return_value = '<html>logged in dashboard</html>'

        with patch.object(session_mod, 'is_login_page', return_value=False):
            ok = session_mod.verify_login_via_fixed_pages(
                handler, 'p1', urls=['/users/want_watch_videos', '/'],
            )
        assert ok is True
        assert handler.get_page.call_count == 2

    def test_returns_false_when_any_page_is_login_wall(self):
        from javdb.spider.fetch import session as session_mod

        handler = MagicMock()
        handler.get_page.return_value = '<html>login form</html>'

        with patch.object(session_mod, 'is_login_page', return_value=True):
            ok = session_mod.verify_login_via_fixed_pages(
                handler, 'p1', urls=['/users/want_watch_videos'],
            )
        assert ok is False

    def test_returns_false_when_fetch_returns_empty(self):
        from javdb.spider.fetch.session import (
            verify_login_via_fixed_pages,
        )
        handler = MagicMock()
        handler.get_page.return_value = None
        ok = verify_login_via_fixed_pages(handler, 'p1', urls=['/foo'])
        assert ok is False

    def test_relative_paths_are_prefixed_with_base_url(self):
        from javdb.spider.fetch import session as session_mod

        handler = MagicMock()
        handler.get_page.return_value = '<html>ok</html>'

        with patch.object(session_mod, 'BASE_URL', 'https://javdb.com'), \
                patch.object(session_mod, 'is_login_page', return_value=False):
            session_mod.verify_login_via_fixed_pages(
                handler, 'p1', urls=['/users/want_watch_videos'],
            )

        called_url = handler.get_page.call_args.args[0]
        assert called_url == 'https://javdb.com/users/want_watch_videos'


class TestLoginBudgetReduction:
    """``state.deduct_proxy_login_budget`` shrinks budget for banned proxies."""

    def _reset(self, *, budget, attempts=0, per_proxy=None):
        import javdb.spider.runtime.state as st
        st.login_total_budget = budget
        st.login_total_attempts = attempts
        st.login_attempts_per_proxy.clear()
        if per_proxy:
            st.login_attempts_per_proxy.update(per_proxy)
        st._login_budget_deducted_proxies.clear()

    def test_deducts_full_per_proxy_limit_when_unused(self):
        import javdb.spider.runtime.state as st
        from javdb.spider.runtime.config import (
            LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
        )
        self._reset(budget=4 * LOGIN_ATTEMPTS_PER_PROXY_LIMIT)
        original = st.login_total_budget

        deducted = st.deduct_proxy_login_budget('proxy-x')
        assert deducted == LOGIN_ATTEMPTS_PER_PROXY_LIMIT
        assert st.login_total_budget == original - LOGIN_ATTEMPTS_PER_PROXY_LIMIT

    def test_deducts_only_remaining_when_some_attempts_used(self):
        import javdb.spider.runtime.state as st
        from javdb.spider.runtime.config import (
            LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
        )
        self._reset(
            budget=4 * LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
            attempts=2,
            per_proxy={'proxy-x': 2},
        )
        original = st.login_total_budget

        deducted = st.deduct_proxy_login_budget('proxy-x')
        assert deducted == LOGIN_ATTEMPTS_PER_PROXY_LIMIT - 2
        assert st.login_total_budget == original - (LOGIN_ATTEMPTS_PER_PROXY_LIMIT - 2)

    def test_idempotent_for_same_proxy(self):
        import javdb.spider.runtime.state as st
        from javdb.spider.runtime.config import (
            LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
        )
        self._reset(budget=4 * LOGIN_ATTEMPTS_PER_PROXY_LIMIT)

        first = st.deduct_proxy_login_budget('proxy-x')
        before = st.login_total_budget
        second = st.deduct_proxy_login_budget('proxy-x')
        assert first == LOGIN_ATTEMPTS_PER_PROXY_LIMIT
        assert second == 0
        assert st.login_total_budget == before

    def test_never_drops_below_attempts_already_spent(self):
        import javdb.spider.runtime.state as st
        from javdb.spider.runtime.config import (
            LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
        )
        # 1 proxy already spent everything, only 1 attempt total left.
        self._reset(
            budget=LOGIN_ATTEMPTS_PER_PROXY_LIMIT + 1,
            attempts=LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
            per_proxy={'proxy-y': LOGIN_ATTEMPTS_PER_PROXY_LIMIT},
        )
        # Banning a fresh proxy with 0 used attempts would normally subtract
        # the full limit; clamp must keep budget >= login_total_attempts.
        st.deduct_proxy_login_budget('proxy-x')
        assert st.login_total_budget >= st.login_total_attempts

    def test_banned_proxy_runtime_path_calls_deduct(self):
        """``_handle_proxy_banned`` invokes ``deduct_proxy_login_budget``."""
        import javdb.spider.runtime.state as st
        from javdb.infra.request import ProxyBannedError
        from javdb.spider.fetch.fetch_engine import FetchEngine
        from javdb.spider.runtime.config import (
            LOGIN_ATTEMPTS_PER_PROXY_LIMIT,
        )

        # Reset state so we have a known starting budget.
        self._reset(budget=2 * LOGIN_ATTEMPTS_PER_PROXY_LIMIT)
        original_budget = st.login_total_budget

        with patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', _PROXY_POOL), \
                patch('javdb.spider.fetch.fetch_engine.LOGIN_PROXY_NAME', None), \
                patch('javdb.spider.fetch.fetch_engine.RequestHandler', side_effect=_make_handler_stub), \
                patch('javdb.spider.fetch.fetch_engine.create_proxy_pool_from_config', return_value=MagicMock()), \
                patch(
                    'javdb.spider.fetch.fetch_engine.get_ban_manager',
                    return_value=_make_ban_manager_stub(),
                ):
            engine = FetchEngine.simple(
                parse_fn=lambda html, task: {'ok': True},
                use_cookie=False,
                sleep_min=0.01, sleep_max=0.02,
            )
            engine.start()

            def _raise_ban(url, _cf):
                raise ProxyBannedError('proxy-a', 'banned')

            _patch_workers(engine, _raise_ban)
            engine.submit('https://javdb.com/v/x', entry_index='1/1')
            engine.mark_done()
            list(engine.results())
            engine.shutdown()

        # At least one proxy got banned, so budget must have been reduced.
        assert st.login_total_budget < original_budget


class TestEngineTaskLoginVerifiedFlag:
    """``EngineTask.login_verified_after_refresh`` propagates through the engine."""

    def test_default_is_false(self):
        from javdb.spider.fetch.fetch_engine import EngineTask
        assert EngineTask(url='https://x').login_verified_after_refresh is False


class TestLoginCoordinatorVerifiedShortCircuit:
    """When a verified-login task hits the wall again, no extra login fires."""

    def test_verified_task_routed_back_without_relogin(self):
        import javdb.spider.runtime.state as st
        from javdb.spider.fetch.login_coordinator import (
            LoginCoordinator,
        )
        from javdb.spider.fetch.fetch_engine import EngineTask
        import queue as queue_module

        st.login_total_budget = 10
        st.login_total_attempts = 1
        st.login_attempts_per_proxy.clear()
        st.login_failures_per_proxy.clear()
        st._login_budget_deducted_proxies.clear()

        worker = MagicMock()
        worker.worker_id = 0
        worker.proxy_name = 'proxy-a'
        worker.proxy_config = {'name': 'proxy-a'}
        worker._handler = MagicMock()
        worker._handler.config = MagicMock()

        coord = LoginCoordinator(all_workers=[worker], login_proxy_name=None)
        coord.logged_in_worker_id = 0  # this worker IS the logged-in worker

        task = EngineTask(
            url='https://x', entry_index='1/1',
            login_verified_after_refresh=True,
        )
        task_q: queue_module.Queue = queue_module.Queue()
        login_q: queue_module.Queue = queue_module.Queue()

        with patch(
            'javdb.spider.fetch.login_coordinator.attempt_login_refresh',
        ) as mock_login:
            coord.handle_login_required(
                worker=worker, task=task, video_code='V-1',
                login_queue=login_q, task_queue=task_q,
            )
        # No login attempt should fire.
        mock_login.assert_not_called()
        # Task should be re-queued to the regular task queue with proxy marked failed.
        assert 'proxy-a' in task.failed_proxies
        assert task_q.qsize() == 1
        assert login_q.qsize() == 0


class TestDrainRemaining:

    def test_drain_remaining_yields_queued_results(self):
        from javdb.spider.fetch.fetch_engine import (
            ParallelFetchBackend, EngineTask, EngineResult, FetchRuntimeState,
        )

        backend = ParallelFetchBackend(
            process_fn=lambda ctx, task: None,
            runtime_state=FetchRuntimeState(use_proxy=False, use_cf_bypass=False),
        )
        t = EngineTask(url='https://javdb.com/v/a', entry_index='1')
        backend._result_queue.put(EngineResult(task=t, success=True, data={'x': 1}))
        backend._result_queue.put(EngineResult(task=t, success=False, error='boom'))

        drained = list(backend.drain_remaining())

        assert [r.success for r in drained] == [True, False]
        assert drained[0].data == {'x': 1}
        assert drained[1].error == 'boom'

    def test_drain_remaining_empty_when_no_results(self):
        from javdb.spider.fetch.fetch_engine import (
            ParallelFetchBackend, FetchRuntimeState,
        )

        backend = ParallelFetchBackend(
            process_fn=lambda ctx, task: None,
            runtime_state=FetchRuntimeState(use_proxy=False, use_cf_bypass=False),
        )

        assert list(backend.drain_remaining()) == []


class TestRunLifecycle:

    def test_run_drives_lifecycle_in_order(self):
        from javdb.spider.fetch.fetch_engine import (
            ParallelFetchBackend, EngineTask, EngineResult, FetchRuntimeState,
        )

        backend = ParallelFetchBackend(
            process_fn=lambda ctx, task: None,
            runtime_state=FetchRuntimeState(use_proxy=False, use_cf_bypass=False),
        )
        calls = []
        backend.start = lambda: calls.append('start')
        backend.submit_task = lambda task: calls.append(('submit', task.url))
        backend.mark_done = lambda: calls.append('mark_done')
        backend.shutdown = lambda **_kw: (calls.append('shutdown'), [])[1]
        # Iteration happens between mark_done and shutdown without extra calls.
        backend.results = lambda: iter(
            [EngineResult(task=EngineTask(url='x'), success=True)]
        )

        tasks = [EngineTask(url='a'), EngineTask(url='b')]
        results = list(backend.run(tasks))

        assert calls == ['start', ('submit', 'a'), ('submit', 'b'),
                         'mark_done', 'shutdown']
        assert len(results) == 1
        assert results[0].success is True

    def test_run_shuts_down_even_when_results_raises(self):
        import pytest
        from javdb.spider.fetch.fetch_engine import (
            ParallelFetchBackend, EngineTask, FetchRuntimeState,
        )

        backend = ParallelFetchBackend(
            process_fn=lambda ctx, task: None,
            runtime_state=FetchRuntimeState(use_proxy=False, use_cf_bypass=False),
        )
        calls = []
        backend.start = lambda: None
        backend.submit_task = lambda task: None
        backend.mark_done = lambda: None
        backend.shutdown = lambda **_kw: (calls.append('shutdown'), [])[1]

        def _boom():
            raise RuntimeError('boom')
            yield  # pragma: no cover — makes _boom a generator

        backend.results = _boom

        with pytest.raises(RuntimeError, match='boom'):
            list(backend.run([EngineTask(url='a')]))

        assert calls == ['shutdown']

    def test_run_shuts_down_even_when_submit_raises(self):
        import pytest
        from javdb.spider.fetch.fetch_engine import (
            ParallelFetchBackend, EngineTask, FetchRuntimeState,
        )

        backend = ParallelFetchBackend(
            process_fn=lambda ctx, task: None,
            runtime_state=FetchRuntimeState(use_proxy=False, use_cf_bypass=False),
        )
        calls = []
        backend.start = lambda: None

        def _submit(_task):
            calls.append('submit')
            raise RuntimeError('boom')

        backend.submit_task = _submit
        backend.mark_done = lambda: calls.append('mark_done')
        backend.shutdown = lambda **_kw: (calls.append('shutdown'), [])[1]
        backend.results = lambda: iter([])

        with pytest.raises(RuntimeError, match='boom'):
            list(backend.run([EngineTask(url='a')]))

        assert calls == ['submit', 'shutdown']

    def test_run_shuts_down_even_when_start_raises(self):
        import pytest
        from javdb.spider.fetch.fetch_engine import (
            ParallelFetchBackend, EngineTask, FetchRuntimeState,
        )

        backend = ParallelFetchBackend(
            process_fn=lambda ctx, task: None,
            runtime_state=FetchRuntimeState(use_proxy=False, use_cf_bypass=False),
        )
        calls = []
        backend.start = lambda: (_ for _ in ()).throw(RuntimeError('boom'))
        backend.submit_task = lambda task: calls.append('submit')
        backend.mark_done = lambda: calls.append('mark_done')
        backend.shutdown = lambda **_kw: (calls.append('shutdown'), [])[1]
        backend.results = lambda: iter([])

        with pytest.raises(RuntimeError, match='boom'):
            list(backend.run([EngineTask(url='a')]))

        assert calls == ['shutdown']

    def test_facade_run_forwards_to_backend(self):
        from javdb.spider.fetch.fetch_engine import FetchEngine, EngineTask

        engine = FetchEngine.__new__(FetchEngine)
        engine._backend = MagicMock()
        engine._backend.run.return_value = iter(['r1', 'r2'])

        tasks = [EngineTask(url='u')]
        out = list(engine.run(tasks))

        engine._backend.run.assert_called_once_with(tasks)
        assert out == ['r1', 'r2']


# ---------------------------------------------------------------------------
# login-only routing — pages that only the logged-in worker can serve
# ---------------------------------------------------------------------------

class TestLoginOnlyRouting:
    """Ad-hoc index pages need the session cookie, which lives on exactly one
    worker.  Handing them to any other proxy costs a fetch, a login wall and a
    coordinator round-trip before they get re-routed there anyway."""

    def test_submit_login_only_bypasses_the_shared_task_queue(self):
        from javdb.spider.fetch.fetch_engine import ParallelFetchBackend

        backend = ParallelFetchBackend.__new__(ParallelFetchBackend)
        backend._done = False
        backend._count_lock = threading.Lock()
        backend._submitted = 0
        backend._task_queue = queue_module.Queue()
        backend._login_queue = queue_module.Queue()

        backend.submit('https://javdb.com/actors/X?page=3', login_only=True)

        assert backend._task_queue.empty()
        task = backend._login_queue.get_nowait()
        assert task.login_only is True

    def test_submit_task_honours_login_only_on_prebuilt_tasks(self):
        """``run(tasks)`` submits pre-built tasks through this door — it must
        route them like submit() does, not dump them on the shared queue."""
        from javdb.spider.fetch.fetch_engine import EngineTask, ParallelFetchBackend

        backend = ParallelFetchBackend.__new__(ParallelFetchBackend)
        backend._done = False
        backend._count_lock = threading.Lock()
        backend._submitted = 0
        backend._task_queue = queue_module.Queue()
        backend._login_queue = queue_module.Queue()

        backend.submit_task(EngineTask(url='u', login_only=True))
        backend.submit_task(EngineTask(url='u2'))

        assert backend._login_queue.get_nowait().url == 'u'
        assert backend._task_queue.get_nowait().url == 'u2'

    def test_has_login_worker_is_false_before_start(self):
        from javdb.spider.fetch.fetch_engine import ParallelFetchBackend

        backend = ParallelFetchBackend.__new__(ParallelFetchBackend)
        backend._coordinator = None
        assert backend.has_login_worker is False

    def test_low_queue_pressure_shortcut_is_skipped_for_login_only_tasks(self):
        """That shortcut drops CF bypass so a *different* proxy can retry —
        pointless for a login-only task, since no other proxy has the cookie."""
        from javdb.spider.fetch.fetch_engine import EngineTask, WorkerContext

        def _fetch(task):
            ctx = WorkerContext.__new__(WorkerContext)
            ctx._current_task = task
            ctx._last_used_cf = False
            worker = MagicMock()
            worker._should_prefer_bypass.return_value = False
            worker._site_challenge_active.return_value = False
            worker._fetch_html.return_value = None      # direct attempt fails
            worker._active_workers = 8
            ctx._worker = worker
            with patch.object(
                WorkerContext, 'queue_pressure',
                new_callable=lambda: property(lambda _self: 'low'),
            ), patch.object(
                WorkerContext, 'is_expired',
                new_callable=lambda: property(lambda _self: False),
            ):
                return ctx.fetch('https://javdb.com/actors/X?page=3'), worker

        # Ordinary task: bail out early, let another proxy have it.
        _, worker = _fetch(EngineTask(url='u'))
        assert worker._fetch_html.call_count == 1

        # Login-only task: stay on it and try the CF bypass.
        _, worker = _fetch(EngineTask(url='u', login_only=True))
        assert worker._fetch_html.call_count > 1

    def test_low_queue_pressure_shortcut_is_suspended_under_a_site_challenge(self):
        """A failed recovery probe must still reach the bypass tier.

        Under a site-wide wall the probe task leads with direct; when that
        fails, re-queuing it to another proxy only buys another failed direct
        attempt, because the wall is not proxy-specific. Bypass is the only
        tier that can answer, so the shortcut has to stand down.
        """
        from javdb.spider.fetch.fetch_engine import EngineTask, WorkerContext

        ctx = WorkerContext.__new__(WorkerContext)
        ctx._current_task = EngineTask(url='u')
        ctx._last_used_cf = False
        worker = MagicMock()
        worker._should_prefer_bypass.return_value = False   # probe: direct first
        worker._site_challenge_active.return_value = True
        worker._fetch_html.return_value = None
        worker._active_workers = 8
        ctx._worker = worker

        with patch.object(
            WorkerContext, 'queue_pressure',
            new_callable=lambda: property(lambda _self: 'low'),
        ), patch.object(
            WorkerContext, 'is_expired',
            new_callable=lambda: property(lambda _self: False),
        ):
            ctx.fetch('https://javdb.com/?page=1')

        assert worker._fetch_html.call_count > 1

    def test_bypass_first_falls_back_to_direct_and_marks_recovery(self):
        """Under a site-wide challenge the cascade inverts, and the direct leg
        doubles as the probe that clears the flag once the wall comes down."""
        from javdb.spider.fetch.fetch_engine import EngineTask, WorkerContext

        ctx = WorkerContext.__new__(WorkerContext)
        ctx._current_task = EngineTask(url='u')
        ctx._last_used_cf = True
        worker = MagicMock()
        worker._should_prefer_bypass.return_value = True
        # Bypass fails, direct answers.
        worker._fetch_html.side_effect = [None, '<div class="movie-list"></div>']
        worker._active_workers = 8
        ctx._worker = worker

        with patch.object(
            WorkerContext, 'is_expired',
            new_callable=lambda: property(lambda _self: False),
        ):
            html = ctx.fetch('https://javdb.com/?page=1')

        assert html == '<div class="movie-list"></div>'
        assert [c.args[1] for c in worker._fetch_html.call_args_list] == [True, False]
        worker._mark_site_recovered.assert_called_once_with()
        assert ctx._last_used_cf is False

    def test_bypass_first_returns_bypass_html_without_probing_direct(self):
        from javdb.spider.fetch.fetch_engine import EngineTask, WorkerContext

        ctx = WorkerContext.__new__(WorkerContext)
        ctx._current_task = EngineTask(url='u')
        ctx._last_used_cf = False
        worker = MagicMock()
        worker._should_prefer_bypass.return_value = True
        worker._fetch_html.return_value = '<div class="movie-list"></div>'
        worker._active_workers = 8
        ctx._worker = worker

        with patch.object(
            WorkerContext, 'is_expired',
            new_callable=lambda: property(lambda _self: False),
        ):
            html = ctx.fetch('https://javdb.com/?page=1')

        assert html == '<div class="movie-list"></div>'
        assert worker._fetch_html.call_count == 1
        worker._mark_site_recovered.assert_not_called()
        assert ctx._last_used_cf is True

    def test_configured_login_proxy_absent_from_pool_is_not_an_owner(self):
        """start() filters pre-banned proxies out of the pool but still passes
        LOGIN_PROXY_NAME in.  Claiming ownership no live worker honours would
        strand login_queue forever."""
        from javdb.spider.fetch.login_coordinator import LoginCoordinator

        workers = [SimpleNamespace(proxy_name='proxy-a', worker_id=0)]
        coord = LoginCoordinator(workers, login_proxy_name='proxy-banned')
        assert coord.has_login_owner() is False

        coord._login_proxy_name = 'proxy-a'
        assert coord.has_login_owner() is True

    def test_designated_worker_id_absent_from_pool_is_not_an_owner(self):
        from javdb.spider.fetch.login_coordinator import LoginCoordinator

        workers = [SimpleNamespace(proxy_name='proxy-a', worker_id=0)]
        coord = LoginCoordinator(workers)
        coord.logged_in_worker_id = 7
        assert coord.has_login_owner() is False

        coord.logged_in_worker_id = 0
        assert coord.has_login_owner() is True

    def test_speculation_skips_login_only_tasks(self):
        """Idle workers racing a login-only task would each buy a login wall."""
        from javdb.spider.fetch.fetch_engine import EngineTask, _EngineWorker

        worker = MagicMock(spec=_EngineWorker)
        worker.proxy_name = 'proxy-b'
        worker._in_flight_lock = threading.Lock()
        worker._completed_lock = threading.Lock()
        worker._completed_entries = set()
        worker._in_flight = {
            'page-3': EngineTask(url='u', entry_index='page-3', login_only=True),
        }

        assert _EngineWorker._try_speculative_task(worker) is None

        worker._in_flight['page-3'].login_only = False
        spec = _EngineWorker._try_speculative_task(worker)
        assert spec is not None and spec._speculative is True

    def test_unowned_login_queue_is_drained_by_any_worker(self):
        """When no worker owns the login session, whatever is parked in
        login_queue would starve — only the owner drains it."""
        from javdb.spider.fetch.fetch_engine import EngineTask, _EngineWorker

        parked = EngineTask(url='u', entry_index='page-3', login_only=True)
        worker = MagicMock(spec=_EngineWorker)
        worker.proxy_name = 'proxy-b'
        worker.worker_id = 1
        worker._stop_event = threading.Event()
        worker.login_queue = queue_module.Queue()
        worker.login_queue.put(parked)
        worker.task_queue = queue_module.Queue()
        worker._coordinator = MagicMock()
        worker._coordinator.lock = threading.Lock()
        worker._coordinator.is_login_worker.return_value = False
        worker._coordinator.has_login_owner.return_value = False

        assert _EngineWorker._get_next_task(worker) is parked


class TestShouldPreferBypass:
    """Ordering between the sticky bypass window and the recovery probe.

    The sticky ``--always-bypass-time`` window is unconditional, and permanent
    when the value is 0. An earlier revision short-circuited on it first, so
    the probe counter never advanced and the periodic direct re-test never
    ran — a run that entered sticky mode stayed on the slower tier for its
    whole life even after javdb dropped the wall.
    """

    def _worker(self, *, sticky, site_challenge):
        from javdb.spider.fetch.fetch_engine import _EngineWorker

        worker = _EngineWorker.__new__(_EngineWorker)
        worker._bypass_first_streak = 0
        worker.proxy_name = 'proxy-a'
        worker._runtime = SimpleNamespace(
            proxy=SimpleNamespace(site_challenge_active=site_challenge),
        )
        worker._should_shortcircuit_cf = lambda: sticky
        return worker

    def test_probe_still_fires_while_the_sticky_window_is_open(self):
        from javdb.spider.fetch.fetch_engine import SITE_RECOVERY_PROBE_INTERVAL

        worker = self._worker(sticky=True, site_challenge=True)

        decisions = [
            worker._should_prefer_bypass()
            for _ in range(SITE_RECOVERY_PROBE_INTERVAL)
        ]

        assert decisions[:-1] == [True] * (SITE_RECOVERY_PROBE_INTERVAL - 1)
        assert decisions[-1] is False          # the Nth task probes direct

    def test_sticky_window_alone_still_prefers_bypass(self):
        worker = self._worker(sticky=True, site_challenge=False)

        assert worker._should_prefer_bypass() is True
        assert worker._bypass_first_streak == 0

    def test_neither_trigger_means_direct_first(self):
        worker = self._worker(sticky=False, site_challenge=False)

        assert worker._should_prefer_bypass() is False

    def test_site_challenge_alone_prefers_bypass(self):
        worker = self._worker(sticky=False, site_challenge=True)

        assert worker._should_prefer_bypass() is True

    def test_the_streak_resets_when_the_wall_comes_down(self):
        worker = self._worker(sticky=True, site_challenge=True)
        worker._should_prefer_bypass()
        assert worker._bypass_first_streak == 1

        worker._runtime.proxy.site_challenge_active = False
        worker._should_prefer_bypass()
        assert worker._bypass_first_streak == 0


class TestSiteChallengeRequeueCap:
    """A site-wide wall must not be swept across the whole pool forever.

    Every re-queue costs one bypass timeout, and the wall answers all 28
    proxies identically — an ad-hoc page once burned 80 minutes this way.
    """

    def _worker(self):
        from javdb.spider.fetch.fetch_engine import _EngineWorker
        from javdb.spider.runtime.context import ProxyRunState

        worker = _EngineWorker.__new__(_EngineWorker)
        worker._runtime = SimpleNamespace(proxy=ProxyRunState())
        return worker

    def test_the_streak_is_shared_across_workers(self):
        """The counter lives on the run state, not on one worker."""
        from javdb.spider.runtime.context import ProxyRunState

        shared = SimpleNamespace(proxy=ProxyRunState())
        first, second = self._worker(), self._worker()
        first._runtime = second._runtime = shared

        assert first._note_site_challenge_requeue() == 1
        assert second._note_site_challenge_requeue() == 2
        assert first._note_site_challenge_requeue() == 3

    def test_any_success_resets_the_streak(self):
        worker = self._worker()
        worker._note_site_challenge_requeue()
        worker._note_site_challenge_requeue()

        worker._reset_site_challenge_requeues()

        assert worker._note_site_challenge_requeue() == 1

    def test_a_missing_runtime_is_tolerated(self):
        worker = self._worker()
        worker._runtime = None

        assert worker._note_site_challenge_requeue() == 0
        worker._reset_site_challenge_requeues()      # must not raise

    def test_the_run_gives_up_once_the_cap_is_reached(self):
        """End to end: a permanently walled-off site stops re-queuing."""
        from javdb.spider.fetch.fetch_engine import (
            FetchEngine, SITE_CHALLENGE_REQUEUE_LIMIT,
        )

        ban_mgr = _make_ban_manager_stub()

        def _challenged_handler_stub(*args, **kwargs):
            handler = _make_handler_stub(*args, **kwargs)
            handler.last_site_challenge = True
            return handler

        pool = [
            {'name': f'proxy-{i}', 'http': f'http://h{i}:1',
             'https': f'http://h{i}:1'}
            for i in range(SITE_CHALLENGE_REQUEUE_LIMIT + 4)
        ]

        with patch('javdb.spider.fetch.fetch_engine.RequestHandler', side_effect=_challenged_handler_stub), \
                patch('javdb.spider.fetch.fetch_engine.create_proxy_pool_from_config', return_value=MagicMock()), \
                patch('javdb.spider.fetch.fetch_engine.get_ban_manager', return_value=ban_mgr), \
                patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', pool), \
                patch('javdb.spider.fetch.fetch_engine.LOGIN_PROXY_NAME', None):
            engine = FetchEngine(
                process_fn=lambda _ctx, _task: None,
                use_cookie=False,
                sleep_min=0.01,
                sleep_max=0.02,
            )
            engine.start()
            _patch_workers(engine, lambda url, _cf: '<html></html>')

            engine.submit('https://javdb.com/v/walled', entry_index='walled')
            engine.mark_done()
            results = list(engine.results())
            engine.shutdown()

        ban_mgr.add_ban.assert_not_called()
        assert results
        assert results[0].success is False
        # Whichever terminal path wins the race, the run must stop — never
        # keep sweeping the pool.
        assert results[0].error in (
            'site_challenge_exhausted', 'all_proxies_failed',
        )


class TestLoggedInWorkerSendsCookie:
    """BFR-053: a cookie adopted from the DO only reaches javdb if sent explicitly."""

    def _fetch(self, logged_in_worker_id):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from javdb.spider.fetch.fetch_engine import _EngineWorker

        worker = SimpleNamespace(
            use_cookie=False,
            _share_login_session=False,
            worker_id=3,
            _coordinator=SimpleNamespace(logged_in_worker_id=logged_in_worker_id),
            _handler=MagicMock(),
        )
        worker._holds_login_session = lambda: _EngineWorker._holds_login_session(worker)
        worker._shared_session_cookie = lambda url: _EngineWorker._shared_session_cookie(worker, url)
        _EngineWorker._fetch_html(worker, "https://javdb.com/v/x", False)
        return worker._handler.get_page.call_args.kwargs["use_cookie"]

    def test_logged_in_worker_sends_cookie(self):
        assert self._fetch(logged_in_worker_id=3) is True

    def test_other_workers_keep_use_cookie_false(self):
        assert self._fetch(logged_in_worker_id=1) is False


class TestSharedLoginSession:
    """SHARE_LOGIN_SESSION: every worker's direct requests carry the owner's cookie."""

    URL = 'https://javdb.com/v/x'

    def _workers(self, share=True, owner_cookie="OLD"):
        from javdb.spider.fetch import fetch_engine as fe

        @_engine_patches
        def build(*_mocks):
            backend = fe.ParallelFetchBackend(
                process_fn=lambda ctx, task: None, share_login_session=share,
            )
            with patch.object(fe._EngineWorker, 'start'):
                backend.start()
            return backend

        backend = build()
        owner, other = backend._workers
        backend._coordinator.logged_in_worker_id = owner.worker_id
        owner._handler.config.javdb_session_cookie = owner_cookie
        sent = []
        for w in (owner, other):
            w._handler.get_page.side_effect = lambda url, w=w, **kw: sent.append(
                kw['use_cookie'] and (kw['session_cookie'] or w._handler.config.javdb_session_cookie))
        return backend._coordinator, owner, other, sent

    def test_other_worker_sends_the_owners_cookie_and_follows_a_new_login(self):
        _, owner, other, sent = self._workers()
        other._fetch_html(self.URL, False)
        owner._handler.config.javdb_session_cookie = "NEW"
        other._fetch_html(self.URL, False)
        assert sent == ["OLD", "NEW"]

    def test_borrowed_cookie_never_replaces_the_workers_own(self):
        coordinator, _, other, sent = self._workers()
        other.use_cookie = True  # ad hoc run: this worker may also send its own cookie
        other._handler.config.javdb_session_cookie = "OWN"
        other._fetch_html(self.URL, False)
        coordinator.logged_in_worker_id = None
        other._fetch_html(self.URL, False)
        coordinator.logged_in_worker_id = other.worker_id
        other._fetch_html(self.URL, False)
        assert sent == ["OLD", "OWN", "OWN"]

    @pytest.mark.parametrize('url', [
        'https://evil.example/v/x',
        'http://javdb.com/v/x',
        'https://javdb.com.evil.example/v/x',
        'https://javdb.com@evil.example/v/x',
    ])
    def test_never_shared_with_another_origin(self, url):
        _, _, other, sent = self._workers()
        other._fetch_html(url, False)
        assert sent == [False]

    def test_stale_cookie_is_not_shared_until_replaced(self):
        coordinator, owner, other, sent = self._workers()
        task = SimpleNamespace(url=self.URL, entry_index='1/1', meta={}, failed_proxies=set())
        # A worker may fetch while the remote invalidate call is still running.
        with patch.object(coordinator, '_invalidate_do_state_if_owned',
                          side_effect=lambda: other._fetch_html(self.URL, False)), \
                patch.object(coordinator, '_login_and_verify_with_lease',
                             return_value=(False, None, True)):  # parked behind a peer's login
            coordinator.handle_login_required(
                owner, task, 'ABC-001', queue_module.Queue(), queue_module.Queue())
        assert coordinator.logged_in_worker_id == owner.worker_id
        other._fetch_html(self.URL, False)
        owner._handler.config.javdb_session_cookie = "NEW"
        other._fetch_html(self.URL, False)
        assert sent == [False, False, "NEW"]

    @pytest.mark.parametrize('verified', [True, False])
    def test_new_login_is_shared_only_after_verification(self, verified):
        from javdb.spider.fetch import login_coordinator as lc

        coordinator, owner, other, sent = self._workers()

        def verify(*_args, **_kwargs):  # another worker fetches while it runs
            other._fetch_html(self.URL, False)
            return verified

        with patch.object(coordinator, '_do_login_for_proxy', return_value=(True, 'NEW', None)), \
                patch.object(coordinator, '_persist_accepted_cookie', side_effect=lambda c: c), \
                patch.object(lc, 'LOGIN_VERIFICATION_URLS', ['/users']), \
                patch.object(lc, 'verify_login_via_fixed_pages', side_effect=verify), \
                patch.object(lc, '_sync_refreshed_cookie_to_explicit_api_store', return_value=True), \
                patch.object(lc, '_publish_login_state_to_do'), \
                patch.object(lc, 'PROCESS_LOGIN_LEDGER'):
            coordinator._login_and_verify(owner)
        other._fetch_html(self.URL, False)
        assert sent == [False, "NEW" if verified else False]

    def test_bypass_requests_stay_without_it(self):
        _, _, other, sent = self._workers()
        other._fetch_html(self.URL, True)
        assert sent == [False]

    def test_stops_when_nobody_is_logged_in(self):
        coordinator, _, other, sent = self._workers()
        other._fetch_html(self.URL, False)
        coordinator.logged_in_worker_id = None
        other._fetch_html(self.URL, False)
        assert sent == ["OLD", False]

    def test_no_cookie_to_share(self):
        _, _, other, sent = self._workers(owner_cookie='')
        other._fetch_html(self.URL, False)
        assert sent == [False]

    def test_switched_off(self):
        _, owner, other, sent = self._workers(share=False)
        other._fetch_html(self.URL, False)
        owner._fetch_html(self.URL, False)
        assert sent == [False, "OLD"]

    def test_request_layer_sends_the_per_call_cookie(self):
        from javdb.infra.request import RequestConfig, RequestHandler

        handler = RequestHandler(config=RequestConfig(javdb_session_cookie='OWN'))
        handler.use_curl_cffi = False
        sent = []
        handler._do_request = lambda url, headers, *a, **kw: (
            sent.append(headers.get('Cookie')) or ('<html>' + 'x' * 10000, None))
        for cookie in ('SHARED', None):
            handler.get_page('https://javdb.com/v/x', use_cookie=True,
                             max_retries=1, session_cookie=cookie)
        assert sent == ['_jdb_session=SHARED', '_jdb_session=OWN']

    @pytest.mark.parametrize('enabled', [True, False])
    def test_detail_backend_follows_the_setting(self, monkeypatch, enabled):
        from javdb.spider.detail import parallel_mode

        monkeypatch.setattr(parallel_mode, 'SHARE_LOGIN_SESSION', enabled)
        backend = parallel_mode.build_parallel_detail_backend(use_cookie=False)
        assert backend._share_login_session is enabled


class TestBypassLoginWallForLoggedInWorker:
    """BFR-053: the bypass service sends no cookie, so its login wall is not a stale session."""

    LOGIN_HTML = "<html><head><title>登入 | JavDB</title></head><body></body></html>"
    PAGE_HTML = "<html><head><title>ABC-001</title></head><body>detail</body></html>"

    def _ctx(self, holds_session, pages):
        from unittest.mock import MagicMock
        from javdb.spider.fetch.fetch_engine import WorkerContext

        worker = MagicMock()
        worker._is_task_expired.return_value = False
        worker._should_prefer_bypass.return_value = True
        worker._holds_login_session.return_value = holds_session
        worker._fetch_html.side_effect = pages
        return WorkerContext(worker, MagicMock()), worker

    def test_logged_in_worker_falls_back_to_direct(self):
        ctx, worker = self._ctx(True, [self.LOGIN_HTML, self.PAGE_HTML])
        assert ctx.fetch("https://javdb.com/v/x") == self.PAGE_HTML
        assert [c.args[1] for c in worker._fetch_html.call_args_list] == [True, False]

    def _run_simple(self, holds_session, bypass_first, pages):
        """The same rule on the FetchEngine.simple cascade, which detail pages use."""
        from javdb.spider.fetch.fetch_engine import EngineTask, FetchEngine

        ctx, worker = self._ctx(holds_session, pages)
        worker._should_prefer_bypass.return_value = bypass_first
        worker._queue_pressure = 'normal'
        engine = FetchEngine.simple(parse_fn=lambda html, task: html)
        task = EngineTask(url="https://javdb.com/v/x", entry_index="1/1")
        return engine._process_fn(ctx, task), worker

    def test_simple_cascade_retries_direct_for_the_logged_in_worker(self):
        result, worker = self._run_simple(True, True, [self.LOGIN_HTML, self.PAGE_HTML])
        assert result == self.PAGE_HTML
        assert [c.args[1] for c in worker._fetch_html.call_args_list] == [True, False]

    def test_simple_cascade_bypass_fallback_wall_is_not_a_stale_session(self):
        result, _ = self._run_simple(True, False, [None, self.LOGIN_HTML])
        assert result is None

    @pytest.mark.parametrize('bypass_first, pages', [(True, 1), (False, 2)])
    def test_simple_cascade_still_raises_for_other_workers(self, bypass_first, pages):
        from javdb.spider.fetch.fetch_engine import LoginRequired

        with pytest.raises(LoginRequired):
            self._run_simple(False, bypass_first, [None, self.LOGIN_HTML][-pages:])

    def test_simple_cascade_direct_wall_is_a_stale_session(self):
        from javdb.spider.fetch.fetch_engine import LoginRequired

        with pytest.raises(LoginRequired):
            self._run_simple(True, False, [self.LOGIN_HTML])

    def test_other_workers_still_raise_login_required(self):
        import pytest
        from javdb.spider.fetch.fetch_engine import LoginRequired

        ctx, _ = self._ctx(False, [self.LOGIN_HTML])
        with pytest.raises(LoginRequired):
            ctx.fetch("https://javdb.com/v/x")


class TestPacingPerProxy:
    """ADR-067 D3, D6, D7."""

    def _worker(self):
        from javdb.spider.fetch.fetch_engine import FetchEngine
        from javdb.spider.runtime.context import SpiderRuntime
        from javdb.spider.runtime.sleep import ensure_sleep_runtime

        runtime = SpiderRuntime()
        ensure_sleep_runtime(runtime)
        engine = FetchEngine(
            process_fn=lambda ctx, task: {"ok": True}, use_cookie=False,
            sleep_min=0.01, sleep_max=0.02, runtime=runtime,
        )
        return runtime, engine

    @_engine_patches
    def test_a_penalty_stays_with_its_proxy_and_survives_the_engine(self, *_mocks):
        _, engine = self._worker()
        engine.start()
        a, b = engine._workers
        a._sleep_mgr._penalty_tracker.record_event()
        assert a._sleep_mgr._penalty_tracker.get_penalty_factor() == 1.30
        assert b._sleep_mgr._penalty_tracker.get_penalty_factor() == 1.0
        engine.shutdown()

        _, second = self._worker()
        second.start()
        assert second._workers[0]._sleep_mgr._penalty_tracker.get_penalty_factor() == 1.30
        second.shutdown()

    @_engine_patches
    def test_pause_holds_a_worker_until_it_is_cleared(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import EngineTask

        runtime, engine = self._worker()
        operator = runtime.sleep.movie_sleep_mgr
        operator.set_pause_until_ms(int((time.time() + 60) * 1000))
        engine.start()
        for w in engine._workers:
            w._startup_jitter = 0.01
            w._interruptible_sleep = lambda s: w._stop_event.wait(min(s, 0.02))
        engine.submit_task(EngineTask(url='https://javdb.com/v/a', entry_index='1/1'))
        engine.mark_done()
        time.sleep(0.3)
        assert engine._backend._result_queue.empty()

        operator.set_pause_until_ms(0)
        assert [r.success for r in engine.results()] == [True]
        engine.shutdown()

    @_engine_patches
    def test_a_pause_that_starts_during_the_wait_still_holds(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import EngineTask

        _, engine = self._worker()
        engine.start()
        planned = []

        def plan_sleep(_intended=None):
            planned.append(time.monotonic())
            if len(planned) == 1:
                engine.pause(1.0)  # starts while the worker waits for its slot
            return 0.05, True

        for w in engine._workers:
            w._sleep_mgr.plan_sleep = plan_sleep
        engine.submit_task(EngineTask(url='https://javdb.com/v/a', entry_index='1/1'))
        engine.mark_done()
        assert [r.success for r in engine.results()] == [True]
        # The first slot passed during the pause: the request needs a new one.
        assert len(planned) == 2
        assert planned[1] - planned[0] >= 0.95
        engine.shutdown()

    @_engine_patches
    def test_a_proxy_without_a_name_keeps_its_record_when_its_index_moves(self, *_mocks):
        unnamed = {'http': 'http://127.0.0.1:7002', 'https': 'http://127.0.0.1:7002'}
        named = {'name': 'A', 'http': 'http://127.0.0.1:7001', 'https': 'http://127.0.0.1:7001'}
        records = []
        for pool in ([named, unnamed], [unnamed]):  # A is banned in between
            with patch('javdb.spider.fetch.fetch_engine.PROXY_POOL', pool):
                _, engine = self._worker()
                engine.start()
                w = engine._workers[-1]
                assert w._sleep_mgr._record is w._record
                records.append(w._record)
                engine.shutdown()
        assert records[0] is records[1]

    @_engine_patches
    def test_a_stop_request_ends_the_pause(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import EngineTask

        runtime, engine = self._worker()
        runtime.sleep.movie_sleep_mgr.set_pause_until_ms(int((time.time() + 60) * 1000))
        engine.start()
        engine.submit_task(EngineTask(url='https://javdb.com/v/a', entry_index='1/1'))
        time.sleep(0.1)
        t0 = time.monotonic()
        assert len(engine.shutdown()) == 1
        assert time.monotonic() - t0 < 5
        assert not any(w.is_alive() for w in engine._workers)

    @_engine_patches
    def test_first_request_takes_a_lease_with_its_startup_jitter(self, *_mocks):
        from javdb.proxy.coordinator.proxy_coordinator_client import LeaseResult
        from javdb.spider.fetch.fetch_engine import EngineTask
        from javdb.spider.runtime.sleep import proxy_record

        _, engine = self._worker()
        engine.start()
        coordinator = MagicMock()
        coordinator.lease.return_value = LeaseResult(
            wait_ms=20, penalty_factor=1.0, server_time_ms=0, reason="ok")
        for w in engine._workers:
            w._startup_jitter = 0.01
            w._sleep_mgr.set_coordinator(coordinator, w.proxy_name)
        engine.submit_task(EngineTask(url='https://javdb.com/v/a', entry_index='1/1'))
        engine.mark_done()
        assert [r.success for r in engine.results()] == [True]
        engine.shutdown()
        (proxy, intended_ms), _ = coordinator.lease.call_args
        assert coordinator.lease.call_count == 1 and intended_ms == 10
        assert proxy_record(proxy).requests == 1

    @_engine_patches
    def test_a_ban_leaves_the_pace_of_the_others_alone(self, *_mocks):
        from javdb.spider.fetch.fetch_engine import EngineTask

        _, engine = self._worker()
        engine.start()
        a, b = engine._workers
        before = b._sleep_mgr._effective_range()
        for i in range(200):
            a.task_queue.put(EngineTask(url=f'https://javdb.com/v/{i}', entry_index='x'))
        a._handle_proxy_banned(EngineTask(url='https://javdb.com/v/a', entry_index='1/1'))
        assert b._sleep_mgr._effective_range() == before
        engine.shutdown()

    @_engine_patches
    def test_pause_holds_every_worker(self, *_mocks):
        _, engine = self._worker()
        engine.start()
        engine.pause(1800)
        assert all(1790 < w._sleep_mgr.pause_remaining() <= 1800 for w in engine._workers)
        engine.shutdown()

    @_engine_patches
    def test_pace_leaves_out_idle_time(self, *_mocks):
        """Waiting for work, in an engine or between two, is not the pace."""
        from javdb.spider.fetch.fetch_engine import EngineTask

        with patch('javdb.spider.fetch.fetch_engine._PACE_LOG_MIN_PAGES', 1), \
                patch('javdb.spider.fetch.fetch_engine.logger') as log:
            for _ in range(2):
                time.sleep(0.6)  # between two phases
                _, engine = self._worker()
                engine.start()
                for w in engine._workers:
                    w._startup_jitter = 0.01
                    w._process_fn = lambda ctx, task: time.sleep(0.05) or {"ok": True}
                time.sleep(0.6)  # no task yet
                engine.submit_task(EngineTask(url='https://javdb.com/v/a', entry_index='1/1'))
                engine.mark_done()
                assert len(list(engine.results())) == 1
                engine.shutdown()

        paces = [c.args[3] for c in log.info.call_args_list if "Pace:" in c.args[0]]
        assert len(paces) == 2
        assert all(0.05 <= pace < 0.5 for pace in paces)

    @_engine_patches
    def test_pace_line_reports_and_starts_over(self, *_mocks):
        _, engine = self._worker()
        engine.start()
        engine.shutdown()
        w = engine._workers[0]
        w._record.pace_pages = 30
        w._record.pace_sec = 627.0
        w._record.first_attempt_failures[429] = 2

        with patch('javdb.spider.fetch.fetch_engine.logger') as log:
            w._log_pace()
            w._log_pace()

        log.info.assert_called_once()
        line = log.info.call_args.args[0] % log.info.call_args.args[1:]
        assert "30 pages, 20.9s per page, penalty 1.00" in line and "429 x2" in line
        assert w._record.pace_pages == 0 and not w._record.first_attempt_failures
