"""Multi-level fallback logic for fetching index and detail pages."""

from javdb.infra.logging import get_logger
from javdb.parsing import parse_detail_page
from javdb.spider.html_validators import validate_index_html as _validate_index_html_fast
from javdb.spider.url_helper import get_page_url as _url_helper_get_page_url
from javdb.infra.request import ProxyBannedError, ProxyExhaustedError

import javdb.spider.runtime.state as state
from javdb.spider.fetch.session import is_login_page, can_attempt_login, attempt_login_refresh
from javdb.spider.runtime.config import (
    BASE_URL,
    CF_BYPASS_ENABLED, CF_BYPASS_SERVICE_PORT, CF_BYPASS_VIA_PROXY,
    PROXY_MODE,
)
from javdb.proxy.policy import is_cf_bypass_reachable
from javdb.spider.runtime.sleep import ensure_sleep_runtime, movie_sleep_mgr as _sleep_mgr

logger = get_logger(__name__)


def _parse_detail_to_tuple(html):
    """Parse detail HTML into the spider's legacy fields plus rich detail.

    Returns ``(magnets, actor_info, actor_gender, actor_link, supporting,
    parse_success, movie_detail)`` sourced directly from ``parse_detail_page``.
    """
    detail = parse_detail_page(html)
    return (
        detail.get_magnets_as_legacy(),
        detail.get_first_actor_name(),
        detail.get_first_actor_gender() or '',
        detail.get_first_actor_href() or '',
        detail.get_supporting_actors_json() or '',
        detail.parse_success,
        detail,
    )


def _resolve_runtime(runtime=None):
    return runtime or state.get_active_runtime()


def _resolve_proxy_pool(runtime=None):
    runtime = _resolve_runtime(runtime)
    return (
        runtime.services.proxy_pool
        if runtime is not None
        else state.get_legacy_proxy_pool()
    )


def _sleep_manager(runtime=None):
    runtime = _resolve_runtime(runtime)
    if runtime is not None:
        return ensure_sleep_runtime(runtime).movie_sleep_mgr
    return _sleep_mgr


def _proxy_needs_cf_bypass(proxy_name: str, *, runtime=None) -> bool:
    return state.proxy_needs_cf_bypass(proxy_name, runtime=runtime)


def _mark_proxy_cf_bypass(proxy_name: str, *, runtime=None) -> None:
    state.mark_proxy_cf_bypass(proxy_name, runtime=runtime)


def _save_proxy_ban_html(html_content, proxy_name, page_num, *, runtime=None):
    path = state.save_proxy_ban_html(html_content, proxy_name, page_num)
    runtime = _resolve_runtime(runtime)
    if runtime is not None and path is not None:
        legacy_proxy_ban_html_files = state.get_legacy_proxy_ban_html_files()
        if path in legacy_proxy_ban_html_files:
            legacy_proxy_ban_html_files.remove(path)
        runtime.proxy.proxy_ban_html_files.append(path)
    return path


def _get_page(url, session=None, use_cookie=False, use_proxy=False,
              module_name='unknown', max_retries=3, use_cf_bypass=False,
              *, keep_proxy=False, runtime=None):
    runtime = _resolve_runtime(runtime)
    if runtime is not None:
        request_handler = runtime.services.request_handler
        if request_handler is None:
            logger.error("Request handler not initialized for active runtime.")
            return None
        return request_handler.get_page(
            url=url,
            session=session,
            use_cookie=use_cookie,
            use_proxy=use_proxy,
            module_name=module_name,
            max_retries=max_retries,
            use_cf_bypass=use_cf_bypass,
            keep_proxy=keep_proxy,
        )
    return state.get_page(
        url=url,
        session=session,
        use_cookie=use_cookie,
        use_proxy=use_proxy,
        module_name=module_name,
        max_retries=max_retries,
        use_cf_bypass=use_cf_bypass,
        keep_proxy=keep_proxy,
    )


def _login_refresh_for_spider(use_proxy, *, runtime=None):
    """Call ``attempt_login_refresh`` with proxy context matching the spider's mode.

    When *use_proxy* is ``False`` (``--no-proxy``), login runs via direct
    connection.  When ``True``, the current proxy-pool snapshot is passed as
    explicit arguments so the login endpoint matches the worker/proxy that
    triggered the fallback.
    """
    if not use_proxy:
        return attempt_login_refresh(spider_uses_proxy=False, runtime=runtime)
    proxy_pool = _resolve_proxy_pool(runtime)
    if proxy_pool is not None:
        current = proxy_pool.get_current_proxy()
        if current:
            proxies = {
                k: v
                for k, v in (
                    ('http', current.get('http')),
                    ('https', current.get('https')),
                )
                if v
            }
            if proxies:
                return attempt_login_refresh(
                    explicit_proxies=proxies,
                    explicit_proxy_name=proxy_pool.get_current_proxy_name(),
                    spider_uses_proxy=True,
                    runtime=runtime,
                )
    return attempt_login_refresh(spider_uses_proxy=True, runtime=runtime)


def _effective_cf_bypass(requested: bool) -> bool:
    """Return whether CF bypass should actually be attempted.

    Returns *False* (skip bypass) when the feature is globally disabled or,
    for a genuinely local deployment, when nothing is listening on the
    bypass port.

    The reachability probe only means anything when the bypass service is
    expected on *this* host. With a proxy pool each service lives on its own
    proxy host — under ``CF_BYPASS_VIA_PROXY`` it is reached by tunnelling to
    the proxy's loopback — so probing the runner's ``127.0.0.1`` answers a
    question nobody asked. On GitHub Actions it always failed, which silently
    disabled the entire bypass tier for this path. ``RequestHandler`` already
    tracks per-proxy reachability in ``_bypass_unreachable``, at the only
    layer that knows which host to ask.
    """
    if not requested:
        return False
    if not CF_BYPASS_ENABLED:
        return False
    if PROXY_MODE == 'pool' or CF_BYPASS_VIA_PROXY:
        return True
    if not is_cf_bypass_reachable(port=CF_BYPASS_SERVICE_PORT):
        logger.debug("CF bypass service not reachable on port %d, skipping", CF_BYPASS_SERVICE_PORT)
        return False
    return True


def _sleep_between_fetches(*, runtime=None) -> None:
    """Full adaptive sleep between consecutive top-level fetch attempts."""
    _sleep_manager(runtime).sleep()


def validate_index_html(html: str, page_num: int = 0, context_msg: str = ''):
    """Validate index page HTML and classify the result.

    Tries the fast Rust validator first, then falls back to a full
    BeautifulSoup parse when the Rust layer returns negative.

    Returns:
        (html_or_none, has_movie_list, is_valid_empty)
        - ``html_or_none``: the original *html* on success / valid-empty,
          ``None`` when validation fails completely.
        - ``has_movie_list``: ``True`` if a non-empty movie list was found.
        - ``is_valid_empty``: ``True`` if the page is structurally valid
          but contains no entries (end-of-pagination, empty category, etc.).
    """
    has_movie_list, is_valid_empty = _validate_index_html_fast(html)
    if has_movie_list:
        logger.debug("[Page %d] Success: %s", page_num, context_msg)
        return html, True, False
    if is_valid_empty:
        logger.info("[Page %d] Valid empty page detected: %s", page_num, context_msg)
        return html, False, True

    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    movie_list = soup.find('div', class_=lambda x: x and 'movie-list' in x)
    if movie_list:
        movie_items = movie_list.find_all('div', class_='item')
        if len(movie_items) > 0:
            logger.debug(
                "[Page %d] Success: %s - Found %d movie items",
                page_num, context_msg, len(movie_items),
            )
            return html, True, False
        else:
            logger.info(
                "[Page %d] movie-list exists but is empty (0 items) "
                "- treating as valid empty page", page_num,
            )
            return html, False, True

    page_text = soup.get_text()
    title = soup.find('title')
    title_text = title.text.strip() if title else ""
    age_modal = soup.find('div', class_='modal is-active over18-modal')
    empty_message_div = soup.find('div', class_='empty-message')
    has_no_content_msg = (
        'No content yet' in page_text or
        'No result' in page_text or
        '暫無內容' in page_text or
        '暂无内容' in page_text or
        empty_message_div is not None
    )

    if empty_message_div is not None:
        empty_msg_text = empty_message_div.get_text().strip()
        logger.info(
            "[Page %d] Page exists but has no content (empty-message: '%s')",
            page_num, empty_msg_text,
        )
        return html, False, True
    if not age_modal and has_no_content_msg:
        logger.info(
            "[Page %d] Page exists but has no content (text pattern detected)",
            page_num,
        )
        return html, False, True
    logger.debug(
        "[Page %d] Validation failed (no movie list, title='%s', "
        "age_modal=%s): %s",
        page_num, title_text, age_modal is not None, context_msg,
    )
    return None, False, False


class AdhocLoginFailedError(Exception):
    """Raised when login fails on an index page in adhoc mode, causing the spider to abort."""
    pass

def get_page_url(page_num, custom_url=None):
    """Generate URL for a specific page number."""
    return _url_helper_get_page_url(page_num, BASE_URL, custom_url)


def _page_missing(runtime=None):
    """Whether the last fetch was answered 404, which no other proxy changes."""
    runtime = _resolve_runtime(runtime)
    handler = (
        runtime.services.request_handler if runtime is not None
        else state.get_legacy_request_handler()
    )
    return getattr(handler, 'last_page_missing', False) is True


class _ProxyAttempt:
    """Normalized result of one classify() call inside the per-proxy cascade.

    ``terminal`` stops the cascade and is returned to the caller; ``success``
    distinguishes a genuine win (which marks CF bypass on the escalation path)
    from a terminal-but-not-success outcome (e.g. an index valid-empty page);
    ``payload`` is the caller-specific tuple threaded back unchanged.
    """

    __slots__ = ("terminal", "success", "payload")

    def __init__(self, terminal, success, payload):
        self.terminal = terminal
        self.success = success
        self.payload = payload


def _attempt_proxy_direct_then_cf(proxy_name, *, label, classify, on_banned, runtime=None):
    """Run the shared per-proxy ``direct -> CF-bypass`` cascade for one proxy.

    Both the index and detail twins drive this identical sequence and differ
    only in how they fetch/validate a page and how they react to a ban — those
    two variations are injected as callbacks, keeping this the single home of
    the recovery policy (when to escalate to CF bypass, when to mark a proxy as
    needing bypass).

    Args:
        classify(u_proxy, u_cf, context_msg) -> _ProxyAttempt: fetch + validate/parse.
        on_banned(exc, proxy_name): caller-specific ban side effect.

    Returns:
        ``(attempt_or_None, used_cf, proxy_banned)`` — ``attempt`` is the
        terminal ``_ProxyAttempt`` (or ``None`` when the proxy yielded nothing
        usable), ``used_cf`` whether the winning/last attempt used CF bypass.
    """
    try:
        if _proxy_needs_cf_bypass(proxy_name, runtime=runtime):
            attempt = classify(True, True, f"{label}: Proxy={proxy_name} + CF Bypass (marked)")
            return (attempt if attempt.terminal else None), True, False
        attempt = classify(True, False, f"{label}: Proxy={proxy_name} Direct")
        if attempt.terminal:
            return attempt, False, False
        if _page_missing(runtime):
            return None, False, False
        _sleep_between_fetches(runtime=runtime)
        attempt = classify(True, True, f"{label}: Proxy={proxy_name} + CF Bypass")
        if attempt.terminal:
            if attempt.success:
                _mark_proxy_cf_bypass(proxy_name, runtime=runtime)
            return attempt, True, False
        return None, False, False
    except ProxyBannedError as e:
        on_banned(e, proxy_name)
        return None, False, True


def fetch_index_page_with_fallback(page_url, session, use_cookie, use_proxy,
                                   use_cf_bypass, page_num, is_adhoc_mode=False,
                                   *, runtime=None):
    """Fetch index page with smart multi-level fallback mechanism.

    Fallback Hierarchy (per-proxy, with max_retries=1):
    1. Proxy A: direct request (or CF bypass if proxy is marked)
    2. Proxy A: CF bypass (if not already tried in step 1)
    3. Login refresh (once per runtime, adhoc mode only for index) -> retry
    4. Proxy B: direct request (or CF bypass if proxy is marked)
    5. Proxy B: CF bypass (if not already tried)
    6. Continue through all proxies in the pool

    Returns:
        tuple: (html_content, has_movie_list, proxy_was_banned,
                effective_use_proxy, effective_use_cf_bypass, is_valid_empty_page)
    """
    use_cf_bypass = _effective_cf_bypass(use_cf_bypass)
    runtime = _resolve_runtime(runtime)
    proxy_pool = _resolve_proxy_pool(runtime)
    proxy_was_banned = False
    last_failed_html = None

    def _validate_index_html(html, context_msg):
        """Validate index page HTML. Returns (html, has_movie_list, is_valid_empty)."""
        nonlocal last_failed_html
        result_html, has_movie_list, is_valid_empty = validate_index_html(
            html, page_num=page_num, context_msg=context_msg,
        )
        if result_html is None:
            last_failed_html = html
        return result_html, has_movie_list, is_valid_empty

    def try_fetch(u_proxy, u_cf, context_msg, *, keep_proxy=False):
        nonlocal last_failed_html
        logger.debug(f"[Page {page_num}] {context_msg}...")
        try:
            html = _get_page(page_url, session, use_cookie=use_cookie,
                             use_proxy=u_proxy, module_name='spider',
                             max_retries=1, use_cf_bypass=u_cf,
                             keep_proxy=keep_proxy,
                             runtime=runtime)
            if html:
                if is_login_page(html):
                    logger.warning(f"[Page {page_num}] Login page detected: {context_msg}")
                    if can_attempt_login(
                        is_adhoc_mode, is_index_page=True, runtime=runtime,
                    ):
                        logger.info(f"[Page {page_num}] Attempting login refresh due to login page...")
                        login_ok, _, _proxy = _login_refresh_for_spider(u_proxy, runtime=runtime)
                        if login_ok:
                            _sleep_between_fetches(runtime=runtime)
                            html = _get_page(page_url, session, use_cookie=use_cookie,
                                             use_proxy=u_proxy, module_name='spider',
                                             max_retries=1, use_cf_bypass=u_cf,
                                             keep_proxy=keep_proxy,
                                             runtime=runtime)
                            if html and not is_login_page(html):
                                return _validate_index_html(html, context_msg)
                            elif _page_missing(runtime):
                                return None, False, False
                            else:
                                logger.warning(f"[Page {page_num}] Still login page after refresh")
                                if is_adhoc_mode:
                                    raise AdhocLoginFailedError(
                                        "Login succeeded but index page still requires authentication")
                        else:
                            if is_adhoc_mode:
                                raise AdhocLoginFailedError(
                                    "Login refresh failed on index page")
                    last_failed_html = html
                    return None, False, False
                return _validate_index_html(html, context_msg)
        except (AdhocLoginFailedError, ProxyBannedError, ProxyExhaustedError):
            raise
        except Exception as e:
            logger.debug(f"[Page {page_num}] Failed {context_msg}: {e}")
        return None, False, False

    def phase0_try(u_proxy, u_cf, context_msg):
        """Like try_fetch, but handle ban: get_page() bans + switches pool then re-raises."""
        nonlocal proxy_was_banned
        try:
            return try_fetch(u_proxy, u_cf, context_msg)
        except ProxyBannedError as e:
            logger.warning(
                f"[Page {page_num}] Proxy '{e.proxy_name}' banned during initial attempt: {e.reason}"
            )
            if e.html:
                _save_proxy_ban_html(e.html, e.proxy_name, page_num, runtime=runtime)
            proxy_was_banned = True
            return None, False, False

    def try_proxy_direct_then_cf(proxy_name):
        """Returns (html, success, is_valid_empty, used_cf, proxy_banned)."""
        def classify(u_proxy, u_cf, context_msg):
            html, success, is_valid_empty = try_fetch(
                u_proxy, u_cf, context_msg, keep_proxy=True)
            return _ProxyAttempt(success or is_valid_empty, success,
                                 (html, success, is_valid_empty))

        def on_banned(e, name):
            logger.warning(f"[Page {page_num}] Proxy '{name}' banned during index fetch: {e.reason}")
            if e.html:
                _save_proxy_ban_html(e.html, name, page_num, runtime=runtime)

        attempt, used_cf, banned = _attempt_proxy_direct_then_cf(
            proxy_name, label="Index", classify=classify, on_banned=on_banned, runtime=runtime)
        if attempt is None:
            return None, False, False, used_cf, banned
        html, success, is_valid_empty = attempt.payload
        return html, success, is_valid_empty, used_cf, banned

    # --- Phase 0: Initial Attempt with current proxy ---
    if use_proxy and proxy_pool:
        current_proxy_name = proxy_pool.get_current_proxy_name()
        initial_cf = use_cf_bypass or _proxy_needs_cf_bypass(current_proxy_name, runtime=runtime)
        html, success, is_valid_empty = phase0_try(
            True, initial_cf,
            f"Initial attempt (Proxy={current_proxy_name}, CF={initial_cf})")
        if success:
            return html, True, False, True, initial_cf, False
        if is_valid_empty:
            return html, False, False, True, initial_cf, True
        if not initial_cf and not _page_missing(runtime):
            _sleep_between_fetches(runtime=runtime)
            html, success, is_valid_empty = phase0_try(
                True, True,
                f"Index: Proxy={current_proxy_name} + CF Bypass")
            if success:
                _mark_proxy_cf_bypass(current_proxy_name, runtime=runtime)
                return html, True, False, True, True, False
            if is_valid_empty:
                return html, False, False, True, True, True
        logger.warning(f"[Page {page_num}] Initial attempt failed. Starting fallback...")
    elif not use_proxy:
        html, success, is_valid_empty = try_fetch(
            False, use_cf_bypass,
            f"Initial attempt (No Proxy, CF={use_cf_bypass})")
        if success:
            return html, True, False, False, use_cf_bypass, False
        if is_valid_empty:
            return html, False, False, False, use_cf_bypass, True
        logger.warning(f"[Page {page_num}] Initial attempt failed (no proxy). Starting fallback...")
    else:
        logger.warning(f"[Page {page_num}] No proxy pool configured for initial attempt.")

    if _page_missing(runtime):
        return None, False, proxy_was_banned, use_proxy, use_cf_bypass, False

    # --- Phase 1: Login Refresh ---
    if is_adhoc_mode and can_attempt_login(
        is_adhoc_mode, is_index_page=True, runtime=runtime,
    ):
        logger.info(f"[Page {page_num}] Attempting login refresh...")
        login_success, _new_cookie, _proxy = _login_refresh_for_spider(use_proxy, runtime=runtime)
        if login_success and use_proxy and proxy_pool:
            current_proxy_name = proxy_pool.get_current_proxy_name()
            _sleep_between_fetches(runtime=runtime)
            html, success, is_valid_empty, used_cf, _banned = try_proxy_direct_then_cf(current_proxy_name)
            if success:
                logger.info(f"[Page {page_num}] Login refresh + retry succeeded (Proxy={current_proxy_name}, CF={used_cf})")
                return html, True, False, True, used_cf, False
            if is_valid_empty:
                return html, False, False, True, used_cf, True
            if _banned:
                proxy_was_banned = True
            logger.warning(f"[Page {page_num}] Login refresh completed but index page still failed")
        elif login_success and not use_proxy:
            _sleep_between_fetches(runtime=runtime)
            html, success, is_valid_empty = try_fetch(
                False, use_cf_bypass,
                "Fallback: Retry with refreshed cookie (No Proxy)")
            if success:
                return html, True, False, False, use_cf_bypass, False
            if is_valid_empty:
                return html, False, False, False, use_cf_bypass, True
        elif not login_success:
            if is_adhoc_mode:
                raise AdhocLoginFailedError("Login refresh failed on index page")
            logger.warning(f"[Page {page_num}] Login refresh failed, continuing with proxy pool fallback...")

    if _page_missing(runtime):
        return None, False, proxy_was_banned, use_proxy, use_cf_bypass, False

    # No-proxy mode: only login recovery allowed, skip proxy pool iteration
    if not use_proxy:
        logger.warning(f"[Page {page_num}] No-proxy mode: fallback exhausted (login-only recovery)")
        return last_failed_html, False, False, use_proxy, use_cf_bypass, False

    # --- Phase 2: Iterate through remaining proxies ---
    if proxy_pool is None:
        logger.error(f"[Page {page_num}] Fallback failed: No proxy pool configured")
        return last_failed_html, False, False, use_proxy, use_cf_bypass, False

    max_switches = proxy_pool.get_proxy_count() if PROXY_MODE == 'pool' else 1
    max_switches = min(max_switches, 10)

    # A failed page is no evidence against the proxy (BFR-055), so the sweep only
    # rotates. Real bans arrive as ProxyBannedError, which switches by itself.
    if use_proxy:
        if last_failed_html and not is_adhoc_mode:
            current_proxy_name = proxy_pool.get_current_proxy_name()
            _save_proxy_ban_html(last_failed_html, current_proxy_name, page_num, runtime=runtime)
        if not proxy_was_banned:
            proxy_pool.switch_proxy()

    for _ in range(max_switches):
        _sleep_between_fetches(runtime=runtime)
        current_proxy_name = proxy_pool.get_current_proxy_name()
        html, success, is_valid_empty, used_cf, banned = try_proxy_direct_then_cf(current_proxy_name)
        if success:
            logger.info(f"[Page {page_num}] Index Proxy fallback succeeded (Proxy={current_proxy_name}, CF={used_cf})")
            return html, True, proxy_was_banned, True, used_cf, False
        if is_valid_empty:
            return html, False, proxy_was_banned, True, used_cf, True
        if banned:
            proxy_was_banned = True
            continue
        if _page_missing(runtime):
            return None, False, proxy_was_banned, use_proxy, use_cf_bypass, False
        proxy_pool.switch_proxy()

    logger.error(f"[Page {page_num}] All proxy attempts exhausted.")
    return last_failed_html, False, proxy_was_banned, use_proxy, use_cf_bypass, False


def fetch_detail_page_with_fallback(detail_url, session, use_cookie, use_proxy,
                                    use_cf_bypass, entry_index, is_adhoc_mode=False,
                                    *, runtime=None):
    """Fetch detail page with smart multi-level fallback mechanism.

    Returns:
        tuple: (magnets, actor_info, actor_gender, actor_link, supporting_actors, parse_success,
                movie_detail, effective_use_proxy, effective_use_cf_bypass)
    """
    use_cf_bypass = _effective_cf_bypass(use_cf_bypass)
    runtime = _resolve_runtime(runtime)
    proxy_pool = _resolve_proxy_pool(runtime)
    last_result = ([], '', '', '', '', False, None)

    def try_fetch_and_parse(u_proxy, u_cf, context_msg, skip_sleep=False, *, send_cookie=None, keep_proxy=False):
        """send_cookie: when True/False, overrides outer use_cookie (e.g. after login refresh)."""
        nonlocal last_result
        cookie_flag = use_cookie if send_cookie is None else send_cookie
        logger.debug(f"[{entry_index}] {context_msg}...")
        try:
            html = _get_page(detail_url, session, use_cookie=cookie_flag,
                             use_proxy=u_proxy, module_name='spider',
                             max_retries=1, use_cf_bypass=u_cf,
                             keep_proxy=keep_proxy,
                             runtime=runtime)
            if html:
                if is_login_page(html):
                    logger.warning(f"[{entry_index}] Login page detected: {context_msg}")
                    if can_attempt_login(
                        is_adhoc_mode, is_index_page=False, runtime=runtime,
                    ):
                        logger.info(f"[{entry_index}] Attempting login refresh due to login page...")
                        login_ok, _, _proxy = _login_refresh_for_spider(u_proxy, runtime=runtime)
                        if login_ok:
                            _sleep_between_fetches(runtime=runtime)
                            # After refresh, always send session cookie (run_service often sets use_cookie=False outside adhoc).
                            html = _get_page(detail_url, session, use_cookie=True,
                                             use_proxy=u_proxy, module_name='spider',
                                             max_retries=1, use_cf_bypass=u_cf,
                                             keep_proxy=keep_proxy,
                                             runtime=runtime)
                            if html and not is_login_page(html):
                                m = _parse_detail_to_tuple(html)
                                (
                                    magnets, actor_info, actor_gender,
                                    actor_link, supporting, parse_success,
                                    movie_detail,
                                ) = m
                                if parse_success:
                                    logger.info(f"[{entry_index}] Login refresh succeeded: {context_msg}")
                                    return (
                                        magnets, actor_info, actor_gender,
                                        actor_link, supporting, True,
                                        movie_detail,
                                    )
                                last_result = (
                                    magnets, actor_info, actor_gender,
                                    actor_link, supporting, False,
                                    movie_detail,
                                )
                            else:
                                logger.warning(f"[{entry_index}] Still login page after refresh")
                    return [], '', '', '', '', False, None

                m = _parse_detail_to_tuple(html)
                (
                    magnets, actor_info, actor_gender, actor_link,
                    supporting, parse_success, movie_detail,
                ) = m
                if parse_success:
                    logger.debug(f"[{entry_index}] Success: {context_msg}")
                    return (
                        magnets, actor_info, actor_gender, actor_link,
                        supporting, True, movie_detail,
                    )
                last_result = (
                    magnets, actor_info, actor_gender, actor_link,
                    supporting, False, movie_detail,
                )
                logger.debug(f"[{entry_index}] Parse validation failed (missing magnets): {context_msg}")
            else:
                logger.debug(f"[{entry_index}] Failed to fetch HTML: {context_msg}")
        except (ProxyBannedError, ProxyExhaustedError):
            raise
        except Exception as e:
            logger.debug(f"[{entry_index}] Failed {context_msg}: {e}")
        return [], '', '', '', '', False, None

    def try_proxy_direct_then_cf(proxy_name, skip_sleep=True):
        """Returns (magnets, actor_info, ag, al, sup, success, detail, used_cf, proxy_banned)."""
        def classify(u_proxy, u_cf, context_msg):
            res = try_fetch_and_parse(
                u_proxy, u_cf, context_msg, skip_sleep=skip_sleep, keep_proxy=True)
            return _ProxyAttempt(res[5], res[5], res)

        def on_banned(e, name):
            logger.warning(f"[{entry_index}] Proxy '{name}' banned during detail fetch: {e.reason}")

        attempt, used_cf, banned = _attempt_proxy_direct_then_cf(
            proxy_name, label="Detail", classify=classify, on_banned=on_banned, runtime=runtime)
        if attempt is None:
            return [], '', '', '', '', False, None, used_cf, banned
        res = attempt.payload
        return res[0], res[1], res[2], res[3], res[4], True, res[6], used_cf, banned

    # --- Phase 0: Initial Attempt ---
    detail_proxy_was_banned = False
    if use_proxy and proxy_pool:
        current_proxy_name = proxy_pool.get_current_proxy_name()
        initial_cf = use_cf_bypass or _proxy_needs_cf_bypass(current_proxy_name, runtime=runtime)
        try:
            magnets, actor_info, ag, al, sup, success, movie_detail = try_fetch_and_parse(
                True, initial_cf,
                f"Detail Initial (Proxy={current_proxy_name}, CF={initial_cf})",
                skip_sleep=False)
            if success:
                return magnets, actor_info, ag, al, sup, True, movie_detail, True, initial_cf
            if not initial_cf and not _page_missing(runtime):
                _sleep_between_fetches(runtime=runtime)
                magnets, actor_info, ag, al, sup, success, movie_detail = try_fetch_and_parse(
                    True, True,
                    f"Detail: Proxy={current_proxy_name} + CF Bypass",
                    skip_sleep=True)
                if success:
                    _mark_proxy_cf_bypass(current_proxy_name, runtime=runtime)
                    logger.info(f"[{entry_index}] Detail CF Bypass succeeded with initial proxy={current_proxy_name}")
                    return magnets, actor_info, ag, al, sup, True, movie_detail, True, True
        except ProxyBannedError as e:
            logger.warning(
                f"[{entry_index}] Proxy '{e.proxy_name}' banned during detail initial attempt: {e.reason}"
            )
            detail_proxy_was_banned = True
        logger.warning(f"[{entry_index}] Detail page initial attempt failed. Starting fallback...")
    elif not use_proxy:
        magnets, actor_info, ag, al, sup, success, movie_detail = try_fetch_and_parse(
            False, use_cf_bypass,
            f"Detail Initial (No Proxy, CF={use_cf_bypass})",
            skip_sleep=False)
        if success:
            return magnets, actor_info, ag, al, sup, True, movie_detail, False, use_cf_bypass
        logger.warning(f"[{entry_index}] Detail page initial attempt failed (no proxy). Starting fallback...")
    else:
        logger.warning(f"[{entry_index}] No proxy pool configured for initial attempt.")

    if _page_missing(runtime):
        return (*last_result, use_proxy, use_cf_bypass)

    # --- Phase 1: Login Refresh ---
    if can_attempt_login(
        is_adhoc_mode, is_index_page=False, runtime=runtime,
    ):
        logger.info(f"[{entry_index}] Attempting login refresh...")
        login_success, _new_cookie, _proxy = _login_refresh_for_spider(use_proxy, runtime=runtime)
        if login_success and use_proxy and proxy_pool:
            current_proxy_name = proxy_pool.get_current_proxy_name()
            _sleep_between_fetches(runtime=runtime)
            magnets, actor_info, ag, al, sup, success, movie_detail, used_cf, _banned = try_proxy_direct_then_cf(
                current_proxy_name, skip_sleep=True)
            if success:
                logger.info(f"[{entry_index}] Login refresh + retry succeeded (Proxy={current_proxy_name}, CF={used_cf})")
                return magnets, actor_info, ag, al, sup, True, movie_detail, True, used_cf
            logger.warning(f"[{entry_index}] Login refresh completed but detail page still failed")
        elif login_success and not use_proxy:
            _sleep_between_fetches(runtime=runtime)
            magnets, actor_info, ag, al, sup, success, movie_detail = try_fetch_and_parse(
                False, use_cf_bypass,
                "Detail: Retry with refreshed cookie (No Proxy)",
                skip_sleep=True,
                send_cookie=True,
            )
            if success:
                return magnets, actor_info, ag, al, sup, True, movie_detail, False, use_cf_bypass
        elif not login_success:
            logger.warning(f"[{entry_index}] Login refresh failed, continuing with proxy pool fallback...")

    if _page_missing(runtime):
        return (*last_result, use_proxy, use_cf_bypass)

    # No-proxy mode: only login recovery allowed, skip proxy pool iteration
    if not use_proxy:
        logger.warning(f"[{entry_index}] No-proxy mode: fallback exhausted (login-only recovery)")
        return (
            last_result[0], last_result[1], last_result[2], last_result[3], last_result[4],
            last_result[5], last_result[6], use_proxy, use_cf_bypass,
        )

    # --- Phase 2: Iterate through remaining proxies ---
    if proxy_pool is None:
        logger.error(f"[{entry_index}] Fallback failed: No proxy pool configured")
        return (
            last_result[0], last_result[1], last_result[2], last_result[3], last_result[4],
            last_result[5], last_result[6], use_proxy, use_cf_bypass,
        )

    max_switches = proxy_pool.get_proxy_count() if PROXY_MODE == 'pool' else 1
    max_switches = min(max_switches, 10)

    skip_switch = detail_proxy_was_banned
    for _ in range(max_switches):
        if skip_switch:
            skip_switch = False
        else:
            switched = proxy_pool.switch_proxy()
            if not switched:
                logger.warning(f"[{entry_index}] No more proxies available in pool")
                break
        current_proxy_name = proxy_pool.get_current_proxy_name()
        _sleep_between_fetches(runtime=runtime)
        magnets, actor_info, ag, al, sup, success, movie_detail, used_cf, banned = try_proxy_direct_then_cf(
            current_proxy_name, skip_sleep=True)
        if success:
            logger.info(f"[{entry_index}] Detail Proxy fallback succeeded (Proxy={current_proxy_name}, CF={used_cf})")
            return magnets, actor_info, ag, al, sup, True, movie_detail, True, used_cf
        if banned:
            skip_switch = True
            continue
        if _page_missing(runtime):
            break

    logger.warning(f"[{entry_index}] Detail page fallback exhausted. Returning best available result.")
    return (
        last_result[0], last_result[1], last_result[2], last_result[3], last_result[4],
        last_result[5], last_result[6], use_proxy, use_cf_bypass,
    )
