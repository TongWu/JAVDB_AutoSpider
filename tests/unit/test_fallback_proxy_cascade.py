"""Characterization tests for the per-proxy direct->CF->mark cascade.

These pin the observable behaviour of the single-proxy fallback sequence that
both `fetch_index_page_with_fallback` and `fetch_detail_page_with_fallback`
run (the `try_proxy_direct_then_cf` closure) BEFORE it is hoisted into a shared
`_attempt_via_proxy` helper. They exist so the extraction can be proven
behaviour-preserving: same returns, same `_mark_proxy_cf_bypass` calls, and the
index-saves / detail-does-not-save ban-HTML divergence must survive verbatim.

Each test drives the full twin into Phase 2 (single-proxy pool, login disabled,
non-adhoc) so the cascade runs exactly once, and controls success/failure per
fetch attempt through the validator/parser seam rather than HTML content.
"""

from contextlib import ExitStack
from unittest.mock import patch, MagicMock

import pytest

import javdb.spider.fetch.fallback as fallback_mod
import javdb.spider.runtime.state as state_mod
from javdb.infra.request import ProxyBannedError, RequestConfig, RequestHandler

_STUB = "<html>stub</html>"
_INDEX_FAIL = (None, False, False)            # (html, has_movie_list, is_valid_empty)
_INDEX_OK = (_STUB, True, False)
_DETAIL_FAIL = ([], "", "", "", "", False, None)
_DETAIL_OK = (["magnet:?xt=1"], "Actor", "", "", "", True, object())


def _pool():
    pool = MagicMock()
    pool.get_current_proxy_name.return_value = "P1"
    pool.get_proxy_count.return_value = 1
    pool.mark_failure_and_switch.return_value = True
    return pool


def _common_patches(stack, *, needs_cf, get_page, mark, save):
    """Apply the shared runtime=None fake wiring; return the configured pool."""
    pool = _pool()
    stack.enter_context(patch.object(state_mod, "global_proxy_pool", pool))
    stack.enter_context(patch.object(fallback_mod, "PROXY_MODE", "pool"))
    stack.enter_context(patch.object(fallback_mod, "_sleep_between_fetches"))
    stack.enter_context(patch.object(fallback_mod, "is_login_page", return_value=False))
    stack.enter_context(patch.object(fallback_mod, "can_attempt_login", return_value=False))
    stack.enter_context(patch.object(fallback_mod, "_proxy_needs_cf_bypass", return_value=needs_cf))
    stack.enter_context(patch.object(fallback_mod, "_mark_proxy_cf_bypass", mark))
    stack.enter_context(patch.object(fallback_mod, "_save_proxy_ban_html", save))
    if isinstance(get_page, list):
        stack.enter_context(patch.object(state_mod, "get_page", side_effect=get_page))
    else:
        stack.enter_context(patch.object(state_mod, "get_page", return_value=get_page))
    return pool


def _run_index(validate_seq, **kw):
    mark, save = MagicMock(), MagicMock()
    with ExitStack() as stack:
        _common_patches(stack, mark=mark, save=save, **kw)
        stack.enter_context(patch.object(fallback_mod, "validate_index_html", side_effect=validate_seq))
        result = fallback_mod.fetch_index_page_with_fallback(
            page_url="http://javdb.com/1", session=MagicMock(),
            use_cookie=True, use_proxy=True, use_cf_bypass=False, page_num=1,
        )
    return result, mark, save


def _run_detail(parse_seq, **kw):
    mark, save = MagicMock(), MagicMock()
    with ExitStack() as stack:
        _common_patches(stack, mark=mark, save=save, **kw)
        stack.enter_context(patch.object(fallback_mod, "_parse_detail_to_tuple", side_effect=parse_seq))
        result = fallback_mod.fetch_detail_page_with_fallback(
            detail_url="http://javdb.com/v/abc", session=MagicMock(),
            use_cookie=True, use_proxy=True, use_cf_bypass=False, entry_index="1/10",
        )
    return result, mark, save


# ── Index twin ──────────────────────────────────────────────────────────────

def test_index_phase2_direct_fail_then_cf_success_marks_bypass():
    # Phase0 direct+CF fail, Phase2 direct fails, Phase2 CF succeeds.
    result, mark, save = _run_index(
        validate_seq=[_INDEX_FAIL, _INDEX_FAIL, _INDEX_FAIL, _INDEX_OK],
        needs_cf=False, get_page=_STUB,
    )
    assert result[1] is True            # has_movie_list
    assert result[4] is True            # effective_use_cf_bypass (CF won)
    mark.assert_called_once_with("P1", runtime=None)


def test_index_phase2_marked_proxy_goes_straight_to_cf_without_remark():
    # _proxy_needs_cf_bypass True -> marked CF path; success must NOT re-mark.
    result, mark, save = _run_index(
        validate_seq=[_INDEX_FAIL, _INDEX_OK],
        needs_cf=True, get_page=_STUB,
    )
    assert result[1] is True
    assert result[4] is True
    mark.assert_not_called()


def test_index_phase2_proxy_banned_saves_ban_html():
    # Phase0 direct+CF fail (stub), Phase2 direct raises ProxyBanned.
    result, mark, save = _run_index(
        validate_seq=[_INDEX_FAIL, _INDEX_FAIL],
        needs_cf=False,
        get_page=[_STUB, _STUB, ProxyBannedError("P1", "banned", "<ban/>")],
    )
    assert result[2] is True            # proxy_was_banned
    assert save.called                  # index persists ban HTML


# ── Detail twin ─────────────────────────────────────────────────────────────

def test_detail_phase2_direct_fail_then_cf_success_marks_bypass():
    result, mark, save = _run_detail(
        parse_seq=[_DETAIL_FAIL, _DETAIL_FAIL, _DETAIL_FAIL, _DETAIL_OK],
        needs_cf=False, get_page=_STUB,
    )
    assert result[5] is True            # parse_success
    assert result[8] is True            # effective_use_cf_bypass
    mark.assert_called_once_with("P1", runtime=None)


def test_detail_phase2_marked_proxy_goes_straight_to_cf_without_remark():
    result, mark, save = _run_detail(
        parse_seq=[_DETAIL_FAIL, _DETAIL_OK],
        needs_cf=True, get_page=_STUB,
    )
    assert result[5] is True
    assert result[8] is True
    mark.assert_not_called()


def test_detail_phase2_proxy_banned_does_not_save_ban_html():
    # Divergence from index: detail's ban handler only logs, never saves.
    result, mark, save = _run_detail(
        parse_seq=[_DETAIL_FAIL, _DETAIL_FAIL],
        needs_cf=False,
        get_page=[_STUB, _STUB, ProxyBannedError("P1", "banned", "<ban/>")],
    )
    assert result[5] is False           # parse_success (best-effort empty)
    assert not save.called              # detail never persists ban HTML


# ── URL failures are not proxy failures (BFR-055) ───────────────────────────

class _Handler:
    """Answers per proxy; ``None`` for a failed fetch, 404 for a missing page."""

    def __init__(self, pool, answer):
        self.pool, self.answer = pool, answer
        self.last_page_missing = False
        self.asked = []

    def get_page(self, url, use_cf_bypass=False, **_kw):
        name = self.pool.get_current_proxy_name()
        self.asked.append((name, use_cf_bypass))
        got = self.answer(name)
        self.last_page_missing = got == 404
        return None if got == 404 else got


def _run_with_real_pool(kind, answer, *, adhoc=False, use_proxy=True, size=3,
                        make_handler=_Handler, stub_login_page=True):
    from javdb.rust_core import RustProxyPool
    from javdb.spider.runtime.context import SpiderRuntime

    pool = RustProxyPool(max_failures_before_cooldown=3)
    for i in range(1, size + 1):
        pool.add_proxy(http_url=f"http://seq{i}:1", name=f"seq-{i}")
    runtime = SpiderRuntime()
    runtime.services.proxy_pool = pool
    runtime.services.request_handler = handler = make_handler(pool, answer)
    login = MagicMock(return_value=(True, "cookie", "seq-1"))
    with ExitStack() as stack:
        stack.enter_context(patch.object(fallback_mod, "PROXY_MODE", "pool"))
        stack.enter_context(patch.object(fallback_mod, "_effective_cf_bypass", return_value=False))
        stack.enter_context(patch.object(fallback_mod, "_sleep_between_fetches"))
        if stub_login_page:
            stack.enter_context(patch.object(fallback_mod, "is_login_page", return_value=False))
        stack.enter_context(patch.object(fallback_mod, "can_attempt_login", return_value=adhoc))
        stack.enter_context(patch.object(fallback_mod, "_login_refresh_for_spider", login))
        stack.enter_context(patch.object(fallback_mod, "validate_index_html", return_value=_INDEX_OK))
        stack.enter_context(patch.object(fallback_mod, "_parse_detail_to_tuple", return_value=_DETAIL_OK))
        common = dict(session=MagicMock(), use_cookie=False, use_proxy=use_proxy,
                      use_cf_bypass=False, is_adhoc_mode=adhoc, runtime=runtime)
        if kind == "index":
            result = fallback_mod.fetch_index_page_with_fallback(
                "https://javdb.com/x", page_num=1, **common)
            ok = result[1]
        else:
            result = fallback_mod.fetch_detail_page_with_fallback(
                "https://javdb.com/v/x", entry_index="1/1", **common)
            ok = result[5]
    return ok, result, pool, handler, login


def _assert_uncharged(pool):
    assert [p.failures for p in pool.proxies] == [0, 0, 0]
    assert all(p.is_available for p in pool.proxies)
    assert not any(pool.ban_manager.is_proxy_banned(p.name) for p in pool.proxies)


@pytest.mark.parametrize("adhoc", [False, True])
@pytest.mark.parametrize("kind", ["index", "detail"])
def test_unreadable_page_sweeps_the_pool_without_charging_it(kind, adhoc):
    ok, result, pool, handler, _ = _run_with_real_pool(kind, lambda _name: None, adhoc=adhoc)
    assert not ok
    assert {name for name, _cf in handler.asked} == {"seq-1", "seq-2", "seq-3"}
    _assert_uncharged(pool)
    if kind == "index":
        assert result[2] is False       # proxy_was_banned: nobody was


def _real_handler(pool, _answer):
    """The real proxy selection of RequestHandler.get_page, without the network."""
    handler = RequestHandler(proxy_pool=pool, config=RequestConfig(
        use_curl_cffi=False, proxy_mode="pool", proxy_modules=["spider"]))
    handler.asked = []

    def record(cf):
        def fetch(**kw):
            handler.asked.append((kw["proxies"]["http"], cf))
        return fetch

    handler._get_page_direct = record(False)
    handler._get_page_with_cf_bypass = record(True)
    return handler


@pytest.mark.parametrize("size", [2, 3, 4, 6])
@pytest.mark.parametrize("kind", ["index", "detail"])
def test_sweep_asks_every_proxy_directly_and_through_its_bypass(kind, size):
    """get_page picks a proxy itself; the sweep must not skip any because of it."""
    ok, _result, pool, handler, _ = _run_with_real_pool(
        kind, None, size=size, make_handler=_real_handler)
    assert not ok
    sweep = handler.asked[2:]           # after the two initial attempts
    assert sorted(sweep) == sorted(
        (f"http://seq{i}:1", cf) for i in range(1, size + 1) for cf in (False, True))
    assert all(a[0] == b[0] for a, b in zip(sweep[::2], sweep[1::2]))
    assert [p.failures for p in pool.proxies] == [0] * size


@pytest.mark.parametrize("kind", ["index", "detail"])
def test_working_proxy_stays_current_after_the_sweep(kind):
    ok, _result, pool, _handler, _ = _run_with_real_pool(
        kind, lambda name: _STUB if name == "seq-3" else None)
    assert ok
    assert pool.get_current_proxy_name() == "seq-3"
    _assert_uncharged(pool)


@pytest.mark.parametrize("use_proxy", [True, False])
@pytest.mark.parametrize("kind", ["index", "detail"])
def test_missing_page_ends_the_fallback_at_once(kind, use_proxy):
    ok, _result, pool, handler, login = _run_with_real_pool(
        kind, lambda _name: 404, adhoc=True, use_proxy=use_proxy)
    assert not ok
    assert handler.asked == [("seq-1", False)]
    login.assert_not_called()
    _assert_uncharged(pool)


@pytest.mark.parametrize("kind", ["index", "detail"])
def test_missing_page_found_after_the_login_refresh_ends_it(kind):
    answers = iter([None, None, 404])
    ok, _result, pool, handler, login = _run_with_real_pool(
        kind, lambda _name: next(answers), adhoc=True)
    assert not ok
    login.assert_called_once()
    assert handler.asked == [("seq-1", False), ("seq-1", True), ("seq-1", False)]
    _assert_uncharged(pool)


@pytest.mark.parametrize("kind", ["index", "detail"])
def test_missing_page_behind_a_login_wall_is_not_a_login_failure(kind):
    answers = iter(["login", 404])
    with patch.object(fallback_mod, "is_login_page", lambda html: html == "login"):
        ok, _result, _pool, handler, login = _run_with_real_pool(
            kind, lambda _name: next(answers), adhoc=True, stub_login_page=False)
    assert not ok
    login.assert_called_once()
    assert len(handler.asked) == 2


@pytest.mark.parametrize("kind", ["index", "detail"])
def test_missing_page_found_during_the_sweep_ends_it(kind):
    ok, _result, _pool, handler, _ = _run_with_real_pool(
        kind, lambda name: None if name == "seq-1" else 404)
    assert not ok
    assert handler.asked == [("seq-1", False), ("seq-1", True), ("seq-2", False)]
