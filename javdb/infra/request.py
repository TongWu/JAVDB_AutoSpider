"""
Request Handler for JavDB Spider

This module provides a unified HTTP request handler that supports:
- Direct requests with browser-like headers
- Proxy-based requests with automatic failover
- CloudFlare bypass service integration
- Age verification bypass
- Retry mechanisms with configurable fallback strategies
- curl_cffi integration for better TLS fingerprint (bypasses Cloudflare detection)

Prefers the Rust implementation (``javdb_rust_core``) when available,
falling back to the pure-Python implementation otherwise.

Usage:
    from javdb.infra.request import RequestHandler
    
    handler = RequestHandler(proxy_pool=my_proxy_pool, config=my_config)
    html = handler.get_page(url, use_proxy=True)
"""

import requests
import time
import logging
import threading
from typing import Callable, Optional, Dict, Any, Tuple, Union
from urllib.parse import urljoin, urlparse, quote
from bs4 import BeautifulSoup
from collections import Counter
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# Import masking utilities
from javdb.infra.masking import (
    mask_ip_address,
    mask_proxy_url,
    mask_error,
    mask_headers,
    mask_proxies,
)
from javdb.proxy.policy import should_proxy_module
from javdb.spider.html_validators import (
    is_cf_block_page as _is_cf_block_page,
    is_cf_challenge_page as _is_cf_challenge_page,
    is_login_page as _is_login_page,
    is_maintenance_page as _is_maintenance_page,
    is_missing_page as _is_missing_page,
)

# Connect timeout for the CF bypass service. The service sits on the proxy
# host itself, so a TCP handshake either completes in well under a second or
# the port is firewalled off — waiting the full read timeout (60s) for a
# connect that will never land stalls every worker in turn.
BYPASS_CONNECT_TIMEOUT = 5.0
BYPASS_READ_TIMEOUT = 60.0

# Statuses a forward proxy returns when *it* could not reach the bypass
# service. Squid answers 503 when nothing is listening on the tunnelled
# loopback port, which arrives as an HTTPError rather than a ConnectionError —
# so without these the "bypass is down on this host" cache never fills and the
# proxy is retried, and eventually banned, for a fault it does not have.
_BYPASS_UPSTREAM_UNREACHABLE_STATUSES = frozenset({502, 503, 504})

# How long a host stays in the "its bypass is down" cache before being probed
# again. Forensics on a full run showed these failures flap — 7 of the 9 hosts
# that returned a 5xx had both succeeded before and succeeded after, in the
# same run — so latching a host off for the whole phase retires a service that
# was only briefly unavailable. One minute is long enough that a genuinely dead
# service is not re-probed once per page, short enough that a restarting one
# comes back within the run.
BYPASS_UNREACHABLE_TTL = 60.0


def _describe_bypass_error(error: Optional[Exception]) -> str:
    """Exception name plus the HTTP status, when there is one.

    The status is the whole diagnosis and the name alone hides it: 503 means
    the proxy could not open the connection (the service is refusing), 504
    means it connected and the service never answered (the solver is
    overloaded). Those want opposite fixes, and the status was previously
    DEBUG-only — so an INFO-level run could tell you the bypass was
    unreachable but never why.
    """
    name = type(error).__name__
    status = getattr(getattr(error, 'response', None), 'status_code', None)
    return f"{name} {status}" if status else name


def _is_bypass_unreachable_error(error: Optional[Exception]) -> bool:
    """Whether *error* means this host's bypass service cannot be reached."""
    if isinstance(error, requests.ConnectionError):
        return True
    response = getattr(error, 'response', None)
    return (
        isinstance(error, requests.HTTPError)
        and response is not None
        and response.status_code in _BYPASS_UPSTREAM_UNREACHABLE_STATUSES
    )

# NOTE: there is no Rust request handler. The Rust `requester/` module was a
# phantom adapter — exported from the crate but never driving a fetch — and was
# deleted. All HTTP fetching here is pure-Python (requests + curl_cffi + the
# CF-bypass cascade), which is the load-bearing anti-bot path (curl_cffi's TLS
# fingerprint impersonation is not something reqwest replicates out of the box).

# Try to import curl_cffi for better TLS fingerprint
# curl_cffi mimics real browser TLS fingerprints, bypassing Cloudflare detection
try:
    from curl_cffi import Curl, requests as curl_requests
    CURL_CFFI_AVAILABLE = True
    logger.debug("curl_cffi is available - will use browser-like TLS fingerprint")
except ImportError:
    CURL_CFFI_AVAILABLE = False
    curl_requests = None
    logger.debug("curl_cffi not available - using standard requests library")


def _require_impersonation_support(target: str) -> None:
    """Refuse to start when the installed curl_cffi cannot imitate *target*.

    Otherwise every page fails once inside the client, then waits a second full
    sleep and is retried with a TLS fingerprint that is not a browser's.
    """
    # An alias like "chrome" has no version. The client resolves it to one it
    # supports, but Curl.impersonate() rejects it.
    if not any(char.isdigit() for char in target):
        return
    curl = Curl()
    try:
        supported = curl.impersonate(target) == 0
    finally:
        curl.close()
    if not supported:
        raise RuntimeError(
            f"The installed curl_cffi cannot impersonate '{target}'. "
            "Update it with: pip install -r requirements.txt"
        )


def _blocked_error(response, url: str) -> requests.HTTPError:
    # The email report looks for the wording of the 403 in the logs.
    reason = ("Client Error: Forbidden" if response.status_code == 403
              else "Server Error: Cloudflare challenge")
    return requests.HTTPError(
        f"{response.status_code} {reason} for url: {url}", response=response)


def _status_of(error: Optional[Exception]) -> Optional[int]:
    """HTTP status behind *error*, or None when no response arrived."""
    return getattr(getattr(error, 'response', None), 'status_code', None)


class _PageMissingError(Exception):
    """The site answered 404. Ends every retry; get_page() turns it into None."""


class ProxyBannedError(Exception):
    """Raised when the target site has banned the proxy's IP (HTTP 403 or ban page HTML)."""

    def __init__(self, proxy_name: str, reason: str = '', html: str = ''):
        self.proxy_name = proxy_name
        self.reason = reason
        self.html = html
        super().__init__(f"Proxy '{proxy_name}' banned: {reason}")


class ProxyExhaustedError(Exception):
    """Raised when all proxies are in cooldown/unavailable but none are genuinely banned."""

    def __init__(self, proxy_name: str, reason: str = ''):
        self.proxy_name = proxy_name
        self.reason = reason
        super().__init__(f"Proxy pool exhausted ('{proxy_name}'): {reason}")


@dataclass
class RequestConfig:
    """Configuration for request handler"""
    base_url: str = 'https://javdb.com'
    cf_bypass_service_port: int = 8000
    cf_bypass_port_map: Dict[str, Any] = None
    cf_bypass_enabled: bool = True
    # When True, reach a proxy's CF bypass service by tunnelling through that
    # proxy to 127.0.0.1:<port> instead of dialling {proxy_ip}:<port> directly.
    # Lets each bypass service bind to loopback only (off the public internet);
    # requires the proxy software to allow forwarding to 127.0.0.1.
    cf_bypass_via_proxy: bool = False
    cf_bypass_max_failures: int = 3
    cf_bypass_ban_threshold: int = 6
    cf_turnstile_cooldown: int = 10
    fallback_cooldown: int = 30
    javdb_session_cookie: Optional[str] = None
    proxy_http: Optional[str] = None
    proxy_https: Optional[str] = None
    proxy_modules: list = None
    proxy_mode: str = 'pool'
    # curl_cffi settings for better TLS fingerprint
    use_curl_cffi: bool = True  # Use curl_cffi if available (recommended)
    # Keep in step with the CF bypass service's browser: its cf_clearance is
    # only honoured under the same TLS fingerprint and User-Agent.
    curl_cffi_impersonate: str = 'chrome146'  # Browser to impersonate
    # Injected sleep callable for between-attempt pauses (e.g. MovieSleepManager.sleep).
    # When set, replaces all fixed fallback_cooldown / cf_turnstile_cooldown sleeps
    # inside RequestHandler with a full adaptive sleep (penalty already baked in).
    between_attempt_sleep: Optional[Callable[[], float]] = field(default=None, repr=False)
    # Monotonic deadline for the current task.  When set, the CF bypass
    # fallback cascade bails out early once the deadline is exceeded.
    task_deadline: Optional[float] = field(default=None, repr=False)
    
    def __post_init__(self):
        if self.proxy_modules is None:
            self.proxy_modules = ['spider']
        if self.cf_bypass_port_map is None or not isinstance(self.cf_bypass_port_map, dict):
            self.cf_bypass_port_map = {}


class RequestHandler:
    """
    Unified HTTP request handler with proxy and CF bypass support.
    
    Features:
    - Browser-like headers to avoid detection
    - Proxy pool integration with automatic failover
    - CloudFlare bypass service integration
    - Age verification modal bypass
    - Configurable retry mechanisms
    """
    
    # Browser-like headers for direct requests to javdb.com
    # These mimic Chrome 146 on Windows, the browser the CF bypass service runs,
    # so direct requests and the login's clearance retry present one identity.
    BROWSER_HEADERS = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
        'Accept-Language': 'zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Sec-Fetch-Dest': 'document',
        'Sec-Fetch-Mode': 'navigate',
        'Sec-Fetch-Site': 'none',
        'Sec-Fetch-User': '?1',
        'Sec-Ch-Ua': '"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
        'Sec-Ch-Ua-Mobile': '?0',
        'Sec-Ch-Ua-Platform': '"Windows"',
        'Cache-Control': 'max-age=0',
    }
    
    # Minimal headers for CF bypass service requests
    # The bypass service handles its own headers (User-Agent, cookies, etc.)
    BYPASS_HEADERS = {}
    
    def __init__(self, proxy_pool=None, config: Optional[RequestConfig] = None,
                 penalty_tracker=None, on_cf_event=None,
                 on_request_complete=None, on_site_challenge=None):
        """
        Initialize request handler.

        Args:
            proxy_pool: ProxyPool instance for proxy management
            config: RequestConfig instance with configuration settings
            penalty_tracker: Optional PenaltyTracker for CF event feedback
            on_cf_event: Optional callback invoked after each
                ``penalty_tracker.record_event()``.  Signature is
                ``callback(proxy_name: Optional[str]) -> None`` — the
                current proxy in use is passed positionally so handlers
                that aren't pinned to a single proxy (e.g. the global
                fallback handler that walks the pool) can still address
                the correct per-proxy DO.  Per-worker callbacks usually
                ignore the argument because their closure already binds
                a single proxy.  Used by the cross-instance proxy
                coordinator wiring to notify the per-proxy DO that this
                proxy just hit a CF / failure event, so the DO can
                publish an elevated ``penalty_factor`` to *other* GH
                Actions runners using the same proxy.  Failures are
                silently swallowed (best-effort telemetry; never blocks
                the request).
            on_request_complete: P2-D — optional callback invoked after
                every HTTP attempt with the per-attempt outcome and
                wall-clock latency.  Signature is
                ``callback(proxy_name: Optional[str], kind: str,
                latency_ms: int) -> None`` where ``kind`` is one of
                ``"success"`` / ``"failure"``.  Used by the
                cross-instance proxy coordinator wiring to feed the
                per-proxy ``successEvents`` / ``failureEvents`` /
                ``latencyEma`` health snapshot returned alongside each
                lease.  Best-effort; exceptions are swallowed so a
                slow/unavailable coordinator can't block the request
                hot path.
            on_site_challenge: Optional callback invoked instead of
                ``on_cf_event`` when the CF event was caused by a
                *site-wide* challenge.  Signature is ``callback() -> None``.
                Such a challenge is served to every egress IP, so it is a
                property of the run, not of a proxy — reporting it per
                proxy bans the whole pool for something no proxy caused
                (ADR-043 D7).  The fetch layer uses this to switch the run
                to bypass-first.  Best-effort; exceptions are swallowed.
        """
        self.proxy_pool = proxy_pool
        self.config = config or RequestConfig()
        self.session = requests.Session()
        self.penalty_tracker = penalty_tracker
        self._on_cf_event = on_cf_event
        self._on_request_complete = on_request_complete
        self._on_site_challenge = on_site_challenge

        # Counter for consecutive CF bypass failures (small responses)
        self.cf_bypass_failure_count: int = 0
        self.cf_bypass_force_refresh: bool = False

        # Failed first attempts by HTTP status, else by exception class. The
        # engine's pace log reads and clears it.
        self.first_attempt_failures: Counter = Counter()

        # Set by get_page() when a fetch ultimately failed because the target
        # site served a Cloudflare challenge. Callers (FetchEngine) read it to
        # tell a site-wide block apart from a broken proxy before soft-banning.
        self.last_site_challenge: bool = False

        # Set by get_page() when JavDB answered 404. No other proxy or tier
        # will find the page, so callers stop instead of sweeping the pool.
        self.last_page_missing: bool = False

        # Hosts whose bypass service could not be reached, mapped to when that
        # was last observed. Retrying once per page burns the connect timeout
        # N times, but latching the host off for the whole run retires a
        # service that only blipped — so entries age out after
        # BYPASS_UNREACHABLE_TTL and the host is probed again.
        self._bypass_unreachable: Dict[str, float] = {}

        # Initialize curl_cffi session if available and enabled
        self.curl_cffi_session = None
        self.use_curl_cffi = False
        if CURL_CFFI_AVAILABLE and self.config.use_curl_cffi:
            _require_impersonation_support(self.config.curl_cffi_impersonate)
            try:
                self.curl_cffi_session = curl_requests.Session(
                    impersonate=self.config.curl_cffi_impersonate
                )
                self.use_curl_cffi = True
                logger.debug(f"curl_cffi initialized with impersonate='{self.config.curl_cffi_impersonate}' (better TLS fingerprint)")
            except Exception as e:
                logger.warning(f"Failed to initialize curl_cffi session: {e}")
                self.use_curl_cffi = False
        elif not CURL_CFFI_AVAILABLE and self.config.use_curl_cffi:
            logger.info("curl_cffi not installed - using standard requests (install with: pip install curl_cffi)")

    def _record_request_complete(
        self,
        proxy_name: Optional[str],
        kind: str,
        latency_ms: int,
    ) -> None:
        """P2-D — fire the per-attempt success/failure callback.

        Wraps the optional ``on_request_complete`` callback in a try/except
        so a slow or buggy coordinator can never break the request hot
        path.  ``proxy_name`` is intentionally allowed to be ``None`` so
        direct (no-proxy) requests still go through the same code path
        and the wiring can decide whether to skip them.
        """
        if self._on_request_complete is None:
            return
        try:
            self._on_request_complete(proxy_name, kind, max(0, int(latency_ms)))
        except Exception:  # noqa: BLE001 — telemetry must not block requests
            logger.debug("on_request_complete callback raised", exc_info=True)

    def _record_cf_event(self, proxy_name: Optional[str] = None, *,
                         site_wide: bool = False) -> None:
        """Combined hook for local penalty tracking + cross-instance report.

        Replaces the bare ``penalty_tracker.record_event()`` calls in the
        CF fallback chain.  Always invokes the local tracker first
        (preserves single-instance behaviour) and then the optional
        per-proxy coordinator notifier.

        ``proxy_name`` lets callers in the fallback chain pass the proxy
        that actually triggered the event — required for the global
        handler whose ``on_cf_event`` callback isn't pinned to a single
        proxy (it dispatches to whichever DO matches the current proxy).
        Per-worker callbacks ignore this argument.

        ``site_wide`` marks an event caused by a Cloudflare challenge that
        every egress IP receives.  The local pacing signal still fires —
        backing off while CF pushes back is correct either way — but the
        per-proxy coordinator report is replaced by ``on_site_challenge``.
        Publishing a site-wide wall to each proxy's DO makes all of them
        cross ``CF_AUTO_BAN_THRESHOLD`` at once, which bans the entire pool
        for a condition no proxy can influence (BFR-024, ADR-043 D7).
        ``proxy_name`` is forwarded so the callback can still name the
        observing proxy: the Worker's circuit breaker counts *distinct*
        proxies that saw a wall, which is exactly what tells a site-wide
        outage apart from one unlucky IP.
        """
        if self.penalty_tracker:
            # Local pacing always fires; the tracker's own per-proxy report
            # must not, or a site-wide wall reaches every DO as a ``cf``
            # event through this back door and bans the pool anyway.
            self.penalty_tracker.record_event(publish_remote=not site_wide)

        if site_wide:
            if self._on_site_challenge is not None:
                try:
                    self._on_site_challenge(proxy_name)
                except Exception:  # noqa: BLE001 — telemetry must not block requests
                    logger.debug("on_site_challenge callback raised", exc_info=True)
            return

        if self._on_cf_event is not None:
            try:
                self._on_cf_event(proxy_name)
            except Exception:  # noqa: BLE001 — telemetry must not block requests
                logger.debug("on_cf_event callback raised", exc_info=True)

    def _is_deadline_exceeded(self) -> bool:
        """Return ``True`` if the task-level time budget has been exhausted."""
        d = self.config.task_deadline
        return d is not None and time.monotonic() > d

    def _pause_between_attempts(self, *, legacy_seconds: float) -> None:
        """Sleep between consecutive fetch attempts.

        If ``config.between_attempt_sleep`` is set (injected callable such as
        ``MovieSleepManager.sleep``), it is called directly — penalty factor
        is already baked into the callable's sampling range.

        Otherwise falls back to a fixed ``time.sleep(legacy_seconds)`` to
        preserve backwards compatibility for callers that don't inject a
        sleep callable (tests, standalone tools).

        When a ``task_deadline`` is configured, the sleep is truncated so
        that the fallback cascade can bail out sooner.
        """
        if self._is_deadline_exceeded():
            return
        if self.config.between_attempt_sleep is not None:
            remaining = self._remaining_budget()
            if remaining is not None and remaining < 0.5:
                return
            self.config.between_attempt_sleep()
        elif legacy_seconds > 0:
            remaining = self._remaining_budget()
            if remaining is not None:
                legacy_seconds = min(legacy_seconds, max(0.0, remaining))
            if legacy_seconds > 0:
                time.sleep(legacy_seconds)

    def _remaining_budget(self) -> Optional[float]:
        """Seconds until the task deadline, or ``None`` if no deadline."""
        d = self.config.task_deadline
        if d is None:
            return None
        return d - time.monotonic()

    def should_use_proxy_for_module(self, module_name: str, use_proxy_flag: Optional[bool]) -> bool:
        """
        Check if a specific module should use proxy based on configuration.
        
        Args:
            module_name: Name of the module ('spider', 'qbittorrent', 'pikpak', etc.)
            use_proxy_flag: Proxy override: True=force on, False=force off, None=auto
        
        Returns:
            bool: True if the module should use proxy, False otherwise
        """
        return should_proxy_module(
            module_name, use_proxy_flag, self.config.proxy_modules,
            proxy_mode=self.config.proxy_mode,
        )

    @staticmethod
    def _log_ctx(module_name: str, proxy_name: Optional[str] = None) -> str:
        """Build a log prefix with module/proxy/worker thread context."""
        thread_name = threading.current_thread().name
        parts = [f"[{module_name}]"]
        if proxy_name:
            parts.append(f"[worker={proxy_name}]")
        # Thread name contains worker identity in parallel fetch mode.
        if thread_name and thread_name != 'MainThread':
            parts.append(f"[thread={thread_name}]")
        return ''.join(parts)
    
    @staticmethod
    def extract_ip_from_proxy_url(proxy_url: str) -> Optional[str]:
        """
        Extract IP address or hostname from a proxy URL.
        
        Args:
            proxy_url: Proxy URL (e.g., 'http://user:pass@192.168.1.1:8080')
        
        Returns:
            IP address or hostname, or None if extraction fails
        """
        try:
            parsed = urlparse(proxy_url)
            return parsed.hostname
        except Exception as e:
            # Don't log the actual proxy URL for security
            logger.warning(f"Failed to extract IP from proxy URL: {type(e).__name__}")
            return None
    
    @staticmethod
    def is_ban_page(html: Optional[str]) -> bool:
        """Detect whether the HTML is a JavDB IP-ban page.

        Matches the characteristic text from html/ban.html:
        - English: "banned your access"
        - Chinese: "管理員禁止了你的訪問"
        """
        if not html:
            return False
        return 'banned your access' in html or '管理員禁止了你的訪問' in html

    def get_cf_bypass_service_url(self, proxy_ip: Optional[str] = None) -> str:
        """
        Get the CF bypass service URL based on proxy configuration.
        
        Args:
            proxy_ip: IP address of the proxy server (if using proxy)
        
        Returns:
            CF bypass service URL:
            - Without proxy: http://127.0.0.1:{CF_BYPASS_SERVICE_PORT}
            - With proxy: http://{proxy_ip}:{CF_BYPASS_SERVICE_PORT}
            - With proxy + cf_bypass_via_proxy: http://127.0.0.1:{port}
              (reached by tunnelling through the proxy; see RequestConfig)
        """
        port = self.config.cf_bypass_service_port
        mapping = self.config.cf_bypass_port_map or {}
        if proxy_ip:
            raw = mapping.get(proxy_ip)
            if raw is None and isinstance(mapping.get("proxies"), dict):
                raw = mapping["proxies"].get(proxy_ip)
            if raw is not None:
                try:
                    port = int(raw)
                except (TypeError, ValueError):
                    pass
            # via_proxy: the request is tunnelled through the proxy, which
            # resolves 127.0.0.1 to its own loopback-bound bypass service.
            host = "127.0.0.1" if self.config.cf_bypass_via_proxy else proxy_ip
            return f"http://{host}:{port}"
        raw_local = mapping.get("local")
        raw_default = mapping.get("default")
        chosen = raw_local if raw_local is not None else raw_default
        if chosen is not None:
            try:
                port = int(chosen)
            except (TypeError, ValueError):
                pass
        return f"http://127.0.0.1:{port}"

    def _bypass_cache_key(self, proxy_ip: Optional[str]) -> str:
        """Key for the per-run "this host's bypass is down" cache.

        Under ``CF_BYPASS_VIA_PROXY`` every proxy's bypass URL is
        ``http://127.0.0.1:<port>``, so the URL alone is not a key — one
        proxy's dead service would disable the tier for the whole pool. The
        per-worker handlers each own a single proxy and never collide, but the
        global handler rotates the pool through one handler and does.
        """
        return f"{proxy_ip or 'local'}|{self.get_cf_bypass_service_url(proxy_ip)}"

    def _masked_bypass_base(self, proxy_ip: Optional[str]) -> str:
        """``http://<masked-ip>:<port>`` for log lines.

        The port is read back off the resolved service URL rather than off
        ``cf_bypass_service_port``, so a host remapped through
        ``CF_BYPASS_PORT_MAP`` is reported at the port actually dialled
        instead of the pool-wide default.
        """
        resolved = urlparse(self.get_cf_bypass_service_url(proxy_ip))
        port = resolved.port or self.config.cf_bypass_service_port
        masked_ip = mask_ip_address(proxy_ip) if proxy_ip else '127.0.0.1'
        return f"http://{masked_ip}:{port}"

    def _bypass_is_unreachable(self, cache_key: str) -> bool:
        """Whether this host's bypass is still inside its cool-off window.

        Expired entries are dropped on read, so the next attempt re-probes.
        """
        marked_at = self._bypass_unreachable.get(cache_key)
        if marked_at is None:
            return False
        if time.time() - marked_at < BYPASS_UNREACHABLE_TTL:
            return True
        del self._bypass_unreachable[cache_key]
        return False

    def _mark_bypass_unreachable(self, cache_key: str) -> bool:
        """Start (or restart) the cool-off; True when it was not already open.

        Callers use the return value to log once per window rather than once
        per failed request.
        """
        was_cooling = cache_key in self._bypass_unreachable
        self._bypass_unreachable[cache_key] = time.time()
        return not was_cooling

    @staticmethod
    def is_cf_bypass_failure(html_content: str) -> bool:
        """Check if the CF bypass response indicates a failure.

        The bypass service can return either an explicit error envelope
        (FlareSolverr-style JSON ``{"status":"error", "message":"..."}``)
        or a tiny HTML stub when the upstream challenge could not be
        cleared. Both share the property of being short — large
        responses are virtually always genuine pages even when they
        happen to contain the word "fail" (e.g. "failover", a JS
        callback name, an unrelated 404 page).

        B.6 (2026-05-12): tighten the marker check from a bare
        ``'fail' in html.lower()`` to a small set of specific bypass
        failure phrases. The size cap stays at ``< 1500`` (small bump
        from 1000 to forgive a slightly larger JSON error envelope) so
        a legitimate ~1KB page that happens to contain one of the
        marker phrases (extremely rare) does not get force-retried.
        Returns True only when both the size cap AND one of the
        specific markers match.

        Args:
            html_content: The HTML content returned by bypass service

        Returns:
            True if the response is considered a failure
        """
        if html_content is None:
            return True

        content_size = len(html_content)
        if content_size >= 1500:
            return False

        lowered = html_content.lower()
        # Specific failure fingerprints. Anchored substrings — bare
        # ``fail`` is too noisy and was the original bug.
        markers = (
            '"status":"error"',
            '"status":"fail"',
            '"status": "error"',
            '"status": "fail"',
            'failed to bypass',
            'bypass failed',
            'cloudflare challenge failed',
            'unable to solve challenge',
            'timeout waiting for selector',
            'error solving challenge',
        )
        matched_marker: Optional[str] = next(
            (m for m in markers if m in lowered), None,
        )
        if matched_marker is None:
            return False

        logger.debug(
            "[CF Bypass] Failure detected: size=%d bytes marker=%r",
            content_size, matched_marker,
        )
        return True
    
    def _get_proxies_config(self, module_name: str, use_proxy: bool,
                            keep_proxy: bool = False) -> Tuple[Optional[Dict[str, str]], bool]:
        """
        Get current proxy configuration based on settings.
        Uses round-robin proxy selection to distribute requests across all available proxies.
        
        Returns:
            Tuple of (proxies_dict, use_proxy_pool_mode)
        """
        if not self.should_use_proxy_for_module(module_name, use_proxy):
            return None, False
        
        if self.config.proxy_mode in ('pool', 'single') and self.proxy_pool is not None:
            # Use round-robin proxy selection for load balancing
            proxies = (
                self.proxy_pool.get_current_proxy() if keep_proxy
                else self.proxy_pool.get_next_proxy()
            )
            if proxies:
                return proxies, True
            else:
                logger.debug(f"[{module_name}] Proxy mode '{self.config.proxy_mode}' enabled but no proxy available")
                return None, False
        elif self.config.proxy_http or self.config.proxy_https:
            proxies = {}
            if self.config.proxy_http:
                proxies['http'] = self.config.proxy_http
            if self.config.proxy_https:
                proxies['https'] = self.config.proxy_https
            return proxies, False
        
        return None, False
    
    def _do_request(
        self,
        target_url: str,
        req_headers: Dict,
        req_proxies: Optional[Dict],
        timeout: Union[float, Tuple[float, float]],
        context_msg: str,
        session: Optional[requests.Session] = None,
        *,
        proxy_name: Optional[str] = None,
        report_health: bool = False,
        defer_success_health: bool = False,
    ) -> Tuple[Optional[str], Optional[Exception]]:
        """Execute a single HTTP request using standard requests library.

        ``report_health`` (P2-D) opts the call into the per-proxy
        health-snapshot pipeline: the wall-clock latency is measured and
        emitted via :meth:`_record_request_complete` so the cross-instance
        coordinator can fold the sample into ``successEvents`` /
        ``failureEvents`` / ``latencyEma`` for downstream proxy weighting.
        Requests against the local CF-bypass service (a ``localhost``-style
        port that does NOT carry the spider's outbound proxy) MUST leave
        ``report_health=False`` so their latency doesn't poison the
        proxy-quality metric.
        """
        use_session = session or self.session
        start_monotonic = time.monotonic()
        try:
            logger.debug(f"[{context_msg}] Requesting: {target_url}")
            # P0-7: redact Cookie / Authorization / token-bearing headers and
            # strip proxy credentials before any log emission. Raw mappings
            # used to leak _jdb_session cookies and proxy passwords whenever
            # CI dialed up to DEBUG.
            logger.debug(f"[{context_msg}] Headers: {mask_headers(req_headers)}")
            if req_proxies:
                logger.debug(f"[{context_msg}] Using proxies: {mask_proxies(req_proxies)}")
            
            response = use_session.get(target_url, headers=req_headers, proxies=req_proxies, timeout=timeout)

            elapsed_ms = int((time.monotonic() - start_monotonic) * 1000)

            # P1: honour ``Retry-After`` on rate-limit / overloaded
            # responses so we don't pummel the upstream with the same
            # request the moment they tell us to wait. ``Retry-After``
            # may be a delta-seconds integer or an HTTP-date string —
            # we only parse the simple integer form here (matches what
            # CloudFront / nginx / Cloudflare emit in practice) and cap
            # it to a generous upper bound so a misbehaving header
            # doesn't stall the spider for hours.
            if response.status_code in (429, 503):
                retry_after_raw = response.headers.get('Retry-After', '')
                wait_seconds: Optional[float] = None
                try:
                    wait_seconds = float(int(retry_after_raw))
                except (TypeError, ValueError):
                    wait_seconds = None
                if wait_seconds is not None and wait_seconds > 0:
                    wait_seconds = min(wait_seconds, 60.0)
                    logger.warning(
                        "[%s] HTTP %d from %s with Retry-After=%ss; "
                        "sleeping %.1fs before propagating error to caller.",
                        context_msg, response.status_code, target_url,
                        retry_after_raw, wait_seconds,
                    )
                    time.sleep(wait_seconds)

            # On 403 Forbidden, preserve the response body so callers can
            # inspect it for ban-page patterns before deciding how to handle.
            # Cloudflare may serve its challenge with a 503 as well.
            status = response.status_code
            if status == 403 or (status == 503 and _is_cf_challenge_page(response.text)):
                body = response.text
                logger.debug(f"[{context_msg}] HTTP {status} (body {len(body)} bytes)")
                # A Cloudflare challenge is served to every egress IP alike —
                # charging it to this proxy's health EMA would deflate the
                # whole pool's score for something no proxy can influence.
                if report_health and not _is_cf_challenge_page(body):
                    self._record_request_complete(proxy_name, "failure", elapsed_ms)
                return body, _blocked_error(response, target_url)

            response.raise_for_status()
            
            # Log response details
            content_len = len(response.content)
            text_len = len(response.text)
            logger.debug(f"[{context_msg}] Response: HTTP {response.status_code}, Content-Length: {content_len} bytes, Text-Length: {text_len} chars")
            
            # Log first 200 chars of response for debugging
            preview = response.text[:200].replace('\n', ' ').replace('\r', '')
            logger.debug(f"[{context_msg}] Response preview: {preview}...")
            
            if report_health and not defer_success_health:
                self._record_request_complete(proxy_name, "success", elapsed_ms)
            return response.text, None
        except requests.RequestException as e:
            elapsed_ms = int((time.monotonic() - start_monotonic) * 1000)
            logger.debug(f"[{context_msg}] {type(e).__name__}: {mask_error(str(e))}")
            # A missing page says nothing about the proxy that asked for it.
            if report_health and _status_of(e) != 404:
                self._record_request_complete(proxy_name, "failure", elapsed_ms)
            return None, e
    
    def _do_request_curl_cffi(
        self,
        target_url: str,
        req_headers: Dict,
        req_proxies: Optional[Dict],
        timeout: float,
        context_msg: str,
        *,
        proxy_name: Optional[str] = None,
        report_health: bool = False,
        defer_success_health: bool = False,
    ) -> Tuple[Optional[str], Optional[Exception]]:
        """
        Execute a single HTTP request using curl_cffi for better TLS fingerprint.
        
        curl_cffi uses libcurl backend and can impersonate real browser TLS fingerprints,
        which helps bypass Cloudflare's bot detection.
        
        Args:
            target_url: URL to request
            req_headers: Request headers
            req_proxies: Proxy configuration dict
            timeout: Request timeout in seconds
            context_msg: Context message for logging
        
        Returns:
            Tuple of (response_text, error)
        """
        if not self.use_curl_cffi or self.curl_cffi_session is None:
            logger.debug(f"[{context_msg}] curl_cffi not available, falling back to standard requests")
            return None, Exception("curl_cffi not available")

        start_monotonic = time.monotonic()
        try:
            logger.debug(f"[{context_msg}] [curl_cffi] Requesting: {target_url}")
            logger.debug(f"[{context_msg}] [curl_cffi] Impersonate: {self.config.curl_cffi_impersonate}")
            # Log if Cookie header is present (for debugging login issues)
            # NOTE: Do NOT log actual cookie values - they contain sensitive session secrets
            if 'Cookie' in req_headers:
                # Only log presence and cookie names (not values)
                cookie_str = req_headers['Cookie']
                cookie_names = [part.split('=')[0].strip() for part in cookie_str.split(';') if '=' in part]
                logger.debug(f"[{context_msg}] [curl_cffi] Cookie header present: {len(cookie_names)} cookies ({', '.join(cookie_names)})")
            else:
                logger.debug(f"[{context_msg}] [curl_cffi] No Cookie header in request")
            if req_proxies:
                # Use the shared mask_proxies() helper instead of an ad-hoc
                # dict-comprehension so the curl_cffi and requests paths stay
                # in lock-step on what counts as masked.
                logger.debug(f"[{context_msg}] [curl_cffi] Using proxies: {mask_proxies(req_proxies)}")
            
            # Handle cookie merging when manual Cookie header is present.
            # When curl_cffi session is reused, the session's internal cookie jar can override
            # the Cookie header we set manually. This causes login issues when:
            # 1. First request (without cookie) receives a Set-Cookie from server
            # 2. Session saves this (possibly invalid) cookie
            # 3. Subsequent requests have their Cookie header overridden by session's cookie
            # 
            # Solution: When manual Cookie header is set, we:
            # 1. Extract ALL cookies from session (cf_clearance, over18, __cf_bm, etc.)
            # 2. Merge them with the manual Cookie header (manual cookies take priority)
            # 3. Clear session cookies to prevent override
            # 
            # When NO manual Cookie header is set, preserve all session cookies as-is.
            if 'Cookie' in req_headers:
                # Extract ALL session cookies before clearing
                session_cookies = []
                for cookie_name, cookie_value in self.curl_cffi_session.cookies.items():
                    session_cookies.append(f"{cookie_name}={cookie_value}")
                    logger.debug(f"[{context_msg}] [curl_cffi] Found session cookie: {cookie_name}")
                
                # Merge session cookies with manual Cookie header (manual takes priority)
                if session_cookies:
                    # Parse existing Cookie header to get manual cookie names
                    manual_cookie = req_headers['Cookie']
                    manual_cookie_names = set()
                    for part in manual_cookie.split(';'):
                        if '=' in part:
                            name = part.split('=')[0].strip()
                            manual_cookie_names.add(name)
                    
                    # Only add session cookies that aren't already in manual Cookie
                    cookies_to_add = []
                    for cookie_str in session_cookies:
                        cookie_name = cookie_str.split('=')[0]
                        if cookie_name not in manual_cookie_names:
                            cookies_to_add.append(cookie_str)
                    
                    if cookies_to_add:
                        req_headers['Cookie'] = manual_cookie + '; ' + '; '.join(cookies_to_add)
                        logger.debug(f"[{context_msg}] [curl_cffi] Merged {len(cookies_to_add)} session cookies into Cookie header")
                
                # Clear session cookies to prevent them from overriding our merged Cookie header
                self.curl_cffi_session.cookies.clear()
                logger.debug(f"[{context_msg}] [curl_cffi] Cleared session cookies after merging")
            
            # curl_cffi uses 'proxies' parameter similar to requests
            response = self.curl_cffi_session.get(
                target_url,
                headers=req_headers,
                proxies=req_proxies,
                timeout=timeout
            )

            elapsed_ms = int((time.monotonic() - start_monotonic) * 1000)

            # B.7 (2026-05-12): mirror the requests-branch ``Retry-After``
            # handling so a 429 / 503 from curl_cffi also pauses before
            # propagating the error. ``raise_for_status`` immediately
            # below would otherwise hand control back to the caller's
            # retry loop, which then hammers the upstream during the
            # exact window the server told us to back off in.
            if response.status_code in (429, 503):
                retry_after_raw = response.headers.get('Retry-After', '')
                wait_seconds: Optional[float] = None
                try:
                    wait_seconds = float(int(retry_after_raw))
                except (TypeError, ValueError):
                    wait_seconds = None
                if wait_seconds is not None and wait_seconds > 0:
                    wait_seconds = min(wait_seconds, 60.0)
                    logger.warning(
                        "[%s] [curl_cffi] HTTP %d from %s with Retry-After=%ss; "
                        "sleeping %.1fs before propagating error.",
                        context_msg, response.status_code, target_url,
                        retry_after_raw, wait_seconds,
                    )
                    time.sleep(wait_seconds)

            status = response.status_code
            if status == 403 or (status == 503 and _is_cf_challenge_page(response.text)):
                body = response.text
                logger.debug(f"[{context_msg}] [curl_cffi] HTTP {status} (body {len(body)} bytes)")
                # Same reasoning as the requests branch: a Cloudflare challenge
                # is served to every egress IP, so it is not evidence about
                # this proxy's health. This is the path that actually fires in
                # production — _fetch_direct prefers curl_cffi.
                if report_health and not _is_cf_challenge_page(body):
                    self._record_request_complete(proxy_name, "failure", elapsed_ms)
                return body, _blocked_error(response, target_url)

            response.raise_for_status()
            
            # Log response details
            content_len = len(response.content)
            text_len = len(response.text)
            logger.debug(f"[{context_msg}] [curl_cffi] Response: HTTP {response.status_code}, Content-Length: {content_len} bytes, Text-Length: {text_len} chars")
            
            # Log first 200 chars of response for debugging
            preview = response.text[:200].replace('\n', ' ').replace('\r', '')
            logger.debug(f"[{context_msg}] [curl_cffi] Response preview: {preview}...")
            
            if report_health and not defer_success_health:
                self._record_request_complete(proxy_name, "success", elapsed_ms)
            return response.text, None
        except Exception as e:
            elapsed_ms = int((time.monotonic() - start_monotonic) * 1000)
            logger.debug(f"[{context_msg}] [curl_cffi] {type(e).__name__}: {mask_error(str(e))}")
            # A missing page says nothing about the proxy that asked for it.
            if report_health and _status_of(e) != 404:
                self._record_request_complete(proxy_name, "failure", elapsed_ms)
            return None, e
    
    def _get_bypass_ip(self, req_proxies: Optional[Dict], force_local: bool = False) -> Optional[str]:
        """Get the bypass service IP based on proxy configuration."""
        if force_local or not req_proxies:
            return None  # Will use 127.0.0.1
        proxy_url = req_proxies.get('https') or req_proxies.get('http')
        if proxy_url:
            return self.extract_ip_from_proxy_url(proxy_url)
        return None

    def _build_bypass_proxies(self, req_proxies: Optional[Dict],
                              proxy_ip: Optional[str]) -> Optional[Dict]:
        """Proxy dict for tunnelling the bypass request through the proxy.

        Only non-None when cf_bypass_via_proxy is set and a proxy is in use.
        The bypass URL is always ``http://127.0.0.1:<port>``, so requests'
        ``select_proxy`` needs an ``http`` key — a https-only proxy dict would
        otherwise be ignored and the request would hit the runner's own
        loopback instead of the proxy. Mirror the https entry onto http.
        """
        if not (self.config.cf_bypass_via_proxy and proxy_ip and req_proxies):
            return None
        if 'http' in req_proxies:
            return req_proxies
        if 'https' in req_proxies:
            normalized = dict(req_proxies)
            normalized['http'] = req_proxies['https']
            return normalized
        return req_proxies

    def refresh_bypass_cache(self, url: str, req_proxies: Optional[Dict], 
                              force_local: bool = False, session: Optional[requests.Session] = None) -> bool:
        """
        Refresh the CF bypass cache by sending a request with x-bypass-cache header.
        
        This forces the bypass service to get fresh cf_clearance cookies.
        
        Request format:
        curl "http://{ip}:8000/html?url={encoded_url}" \
          -H "x-bypass-cache: true"
        """
        use_session = session or self.session
        proxy_ip = self._get_bypass_ip(req_proxies, force_local)
        
        # Validate bypass IP based on mode
        if not force_local:
            if req_proxies is None:
                logger.warning(f"[CF Bypass] Cannot refresh cache: no proxy available")
                return False
            elif proxy_ip is None:
                logger.warning(f"[CF Bypass] Cannot refresh cache: failed to extract IP from proxy config")
                return False
        
        bypass_base_url = self.get_cf_bypass_service_url(proxy_ip)
        if self._bypass_is_unreachable(self._bypass_cache_key(proxy_ip)):
            logger.debug("[CF Bypass] Cannot refresh cache: service previously unreachable")
            return False
        encoded_url = quote(url, safe='')
        refresh_url = f"{bypass_base_url}/html?url={encoded_url}"

        # Match _fetch_with_cf_bypass: tunnel through the proxy when
        # cf_bypass_via_proxy is set, otherwise dial the service directly.
        bypass_proxies = self._build_bypass_proxies(req_proxies, proxy_ip)

        # Build headers for cache refresh
        refresh_headers = {
            'x-bypass-cache': 'true'
        }
        
        # Mask the proxy IP in the URL for logging (use 127.0.0.1 when proxy_ip is None)
        masked_bypass_url = f"{self._masked_bypass_base(proxy_ip)}/html?url=..."
        logger.debug(f"[CF Bypass] Refreshing bypass cache: {masked_bypass_url}")
        
        try:
            response = use_session.get(refresh_url, headers=refresh_headers, proxies=bypass_proxies, timeout=120)
            if response.status_code == 200:
                content_size = len(response.content)
                if content_size > 10000:
                    logger.debug(f"[CF Bypass] Cache refresh successful (size={content_size} bytes)")
                    return True
                else:
                    logger.warning(f"[CF Bypass] Cache refresh returned small response (size={content_size} bytes)")
                    return False
            else:
                logger.warning(f"[CF Bypass] Cache refresh failed: HTTP {response.status_code}")
                return False
        except requests.RequestException as e:
            logger.error(f"[CF Bypass] Cache refresh error: {e}")
            return False
    
    def _fetch_with_cf_bypass(self, url: str, req_proxies: Optional[Dict], context_msg: str,
                               force_local: bool = False, use_proxy_bypass: bool = False,
                               session: Optional[requests.Session] = None,
                               proxy_name: Optional[str] = None,
                               validate_html: bool = True) -> Tuple[Optional[str], bool, bool]:
        """
        Fetch using CF bypass service.
        
        Args:
            url: Target URL to fetch
            req_proxies: Proxy configuration (used to determine bypass service IP)
            context_msg: Context message for logging
            force_local: If True, always use local bypass (127.0.0.1) regardless of proxy settings
            use_proxy_bypass: If True, requires proxy for bypass mode
            session: Optional custom session to use
            proxy_name: Proxy name for ban error attribution
            validate_html: False for other sites, whose pages are never JavDB's missing page
        
        Returns:
            tuple: (html_content, success, is_turnstile)
        
        Raises:
            ProxyBannedError: if the returned HTML matches a ban page pattern
        """
        proxy_ip = self._get_bypass_ip(req_proxies, force_local)
        
        # Validate bypass IP based on mode
        if not force_local:
            if req_proxies is None and use_proxy_bypass:
                logger.error(f"[CF Bypass] {context_msg}: No proxy available for proxy bypass mode")
                return None, False, False
            elif req_proxies is not None and proxy_ip is None:
                logger.error(f"[CF Bypass] {context_msg}: Failed to extract IP from proxy config")
                return None, False, False
        
        # Build CF bypass URL: http://{ip}:8000/html?url={encoded_target_url}
        bypass_base_url = self.get_cf_bypass_service_url(proxy_ip)
        encoded_url = quote(url, safe='')
        bypass_url = f"{bypass_base_url}/html?url={encoded_url}"

        cache_key = self._bypass_cache_key(proxy_ip)
        if self._bypass_is_unreachable(cache_key):
            logger.debug(
                f"[CF Bypass] {context_msg}: service previously unreachable, skipping"
            )
            return None, False, False

        # By default the bypass service is dialled directly. With
        # cf_bypass_via_proxy the request is tunnelled through the proxy so the
        # service can bind to loopback on the proxy host (off the public net).
        bypass_proxies = self._build_bypass_proxies(req_proxies, proxy_ip)

        # Mask the proxy IP in the URL for logging (use 127.0.0.1 when proxy_ip is None)
        masked_bypass_base = self._masked_bypass_base(proxy_ip)
        logger.debug(f"[CF Bypass] {context_msg}: {url} -> {masked_bypass_base}/html?url=...")

        html_content, error = self._do_request(
            bypass_url, self.BYPASS_HEADERS, bypass_proxies,
            timeout=(BYPASS_CONNECT_TIMEOUT, BYPASS_READ_TIMEOUT),
            context_msg=f"CF Bypass {context_msg}",
            session=session,
        )

        # The service isn't listening, is firewalled off, or the proxy itself
        # reports it can't be reached. Remember it so the remaining pages skip
        # this proxy's bypass instead of re-paying the timeout on every
        # fallback step.
        if html_content is None and _is_bypass_unreachable_error(error):
            if self._mark_bypass_unreachable(cache_key):
                logger.warning(
                    f"[CF Bypass] {context_msg}: service unreachable at "
                    f"{masked_bypass_base} ({_describe_bypass_error(error)}) — "
                    f"bypass skipped for this proxy for "
                    f"{BYPASS_UNREACHABLE_TTL:.0f}s, then re-probed"
                )

        if html_content:
            # Check for IP ban page before any other inspection
            if self.is_ban_page(html_content):
                raise ProxyBannedError(
                    proxy_name=proxy_name or 'unknown',
                    reason='ban page detected via CF bypass',
                    html=html_content,
                )

            content_size = len(html_content)
            is_challenge = _is_cf_challenge_page(html_content)
            is_bypass_failure = self.is_cf_bypass_failure(html_content)

            logger.debug(f"[CF Bypass] {context_msg} response: size={content_size}, cf_challenge={is_challenge}, bypass_failure={is_bypass_failure}")

            if not is_bypass_failure:
                if is_challenge:
                    logger.warning(f"[CF Bypass] {context_msg} returned Cloudflare challenge page (size={content_size} bytes)")
                    return html_content, False, True
                
                if error is not None:
                    logger.warning(f"[CF Bypass] {context_msg} returned an HTTP error page (size={content_size} bytes)")
                    return html_content, False, False

                if validate_html and _is_missing_page(html_content):
                    raise _PageMissingError(url)

                # Check for age verification modal without content
                # If age modal exists but no movie-list/video-detail, we need to handle over18 via CF bypass
                soup = BeautifulSoup(html_content, 'html.parser')
                age_modal = soup.find('div', class_='modal is-active over18-modal')
                # Also check for valid empty page (e.g. <div class="empty-message">暫無內容</div>)
                empty_message = soup.find('div', class_='empty-message')
                
                # If page has empty-message, it's a valid empty page - return success
                # Note: age modal is just an overlay, doesn't affect content validity
                if empty_message:
                    logger.debug(f"[CF Bypass] {context_msg}: Valid empty page detected ('{empty_message.get_text().strip()}', age_modal={age_modal is not None})")
                    return html_content, True, False
                
                if age_modal:
                    movie_list = soup.find('div', class_=lambda x: x and 'movie-list' in x)
                    detail_content = soup.find('div', class_='video-detail')
                    
                    if not movie_list and not detail_content and not empty_message:
                        # Age modal exists but no content - need to click over18 via CF bypass
                        logger.debug(f"[CF Bypass] {context_msg}: Age modal detected without content, attempting over18 bypass via CF...")
                        
                        over18_link_found = False
                        age_links = age_modal.find_all('a', href=True)
                        for link in age_links:
                            if 'over18' in link.get('href', ''):
                                over18_link_found = True
                                over18_path = link.get('href')
                                over18_url = urljoin(self.config.base_url, over18_path)
                                
                                # Use CF bypass to visit over18 link (sets cookie on bypass server)
                                encoded_over18_url = quote(over18_url, safe='')
                                bypass_over18_url = f"{bypass_base_url}/html?url={encoded_over18_url}"
                                
                                logger.debug(f"[CF Bypass] {context_msg}: Visiting over18 URL via bypass: {over18_url}")
                                self._pause_between_attempts(legacy_seconds=0)
                                
                                over18_content, over18_error = self._do_request(
                                    bypass_over18_url, self.BYPASS_HEADERS, bypass_proxies,
                                    timeout=60, context_msg=f"CF Bypass Over18 {context_msg}",
                                    session=session
                                )
                                
                                if over18_content:
                                    logger.debug(f"[CF Bypass] {context_msg}: Over18 bypass returned {len(over18_content)} bytes, re-fetching original URL...")
                                    self._pause_between_attempts(legacy_seconds=0)
                                    
                                    # Re-fetch the original URL after over18 cookie is set
                                    html_content2, error2 = self._do_request(
                                        bypass_url, self.BYPASS_HEADERS, bypass_proxies,
                                        timeout=60, context_msg=f"CF Bypass Retry {context_msg}",
                                        session=session
                                    )
                                    
                                    if html_content2 and error2 is None:
                                        if validate_html and _is_missing_page(html_content2):
                                            raise _PageMissingError(url)
                                        content_size2 = len(html_content2)
                                        logger.debug(f"[CF Bypass] {context_msg}: After over18 bypass, got {content_size2} bytes")
                                        
                                        # Check if we now have content
                                        soup2 = BeautifulSoup(html_content2, 'html.parser')
                                        movie_list2 = soup2.find('div', class_=lambda x: x and 'movie-list' in x)
                                        detail_content2 = soup2.find('div', class_='video-detail')
                                        # Also check for valid empty page (e.g. <div class="empty-message">暫無內容</div>)
                                        empty_message2 = soup2.find('div', class_='empty-message')
                                        
                                        if movie_list2 or detail_content2:
                                            logger.debug(f"[CF Bypass] {context_msg}: Over18 bypass successful, got content!")
                                            return html_content2, True, False
                                        elif empty_message2:
                                            # Valid empty page - return success
                                            logger.debug(f"[CF Bypass] {context_msg}: Over18 bypass got valid empty page ('{empty_message2.get_text().strip()}')")
                                            return html_content2, True, False
                                        else:
                                            logger.warning(f"[CF Bypass] {context_msg}: Over18 bypass did not help, still no content")
                                else:
                                    logger.warning(f"[CF Bypass] {context_msg}: Over18 bypass request failed")
                                break
                        
                        # If we reach here, age modal was detected without content and bypass failed or wasn't possible
                        if not over18_link_found:
                            logger.warning(f"[CF Bypass] {context_msg}: Age modal detected but no over18 link found")
                        
                        # Return failure since we have age modal but no content
                        logger.warning(f"[CF Bypass] {context_msg}: Age verification bypass failed - returning HTML without valid content")
                        return html_content, False, False
                
                logger.debug(f"[CF Bypass] {context_msg} SUCCESS - got valid HTML (size={content_size} bytes)")
                return html_content, True, False
            else:
                logger.warning(f"[CF Bypass] {context_msg} returned failure response (size={content_size} bytes)")
                return html_content, False, False
        else:
            logger.debug(f"[CF Bypass] {context_msg} returned no content")
            return None, False, False
    
    def _note_pushback(self, html_content: Optional[str], error: Optional[Exception],
                       context_msg: str) -> None:
        """Slow this proxy down when the site itself answered 403, 429 or 503.

        A challenge page is left to the caller, which records it once per page.
        The event stays local: a ``cf`` report would also count toward the
        Worker's auto-ban.
        """
        status = _status_of(error)
        if status not in (403, 429, 503):
            return
        if html_content and _is_cf_challenge_page(html_content):
            return
        logger.warning(f"[Direct] {context_msg} HTTP {status} from the site; slowing down")
        if self.penalty_tracker:
            self.penalty_tracker.record_event(publish_remote=False)

    def _fetch_direct(self, url: str, req_proxies: Optional[Dict], context_msg: str,
                      use_cookie: bool = False, session: Optional[requests.Session] = None,
                      proxy_name: Optional[str] = None,
                      validate_html: bool = True,
                      timeout: float = 30,
                      session_cookie: Optional[str] = None) -> Tuple[Optional[str], bool, bool]:
        """
        Fetch directly without CF bypass. Uses browser-like headers.
        
        If curl_cffi is available, uses it for better TLS fingerprint (recommended).
        Falls back to standard requests library if curl_cffi fails or is not available.
        
        Returns:
            tuple: (html_content, success, is_turnstile)
        
        Raises:
            ProxyBannedError: if the returned HTML matches a ban page pattern
        """
        headers = self.BROWSER_HEADERS.copy()
        cookie = session_cookie or self.config.javdb_session_cookie
        if use_cookie and cookie:
            headers['Cookie'] = f'_jdb_session={cookie}'
        
        html_content = None
        error = None
        
        # Try curl_cffi first if available (better TLS fingerprint).  P2-D —
        # this is a target-site request (proxy carries the actual outbound
        # traffic), so opt into the per-proxy health pipeline.
        should_report = bool(proxy_name and proxy_name != "None")
        success_elapsed_ms = 0
        if self.use_curl_cffi:
            attempt_started = time.monotonic()
            html_content, error = self._do_request_curl_cffi(
                url, headers, req_proxies, timeout=timeout,
                context_msg=f"Direct {context_msg}",
                proxy_name=proxy_name,
                report_health=should_report,
                defer_success_health=True,
            )
            success_elapsed_ms = int((time.monotonic() - attempt_started) * 1000)
            if error is not None:
                self.first_attempt_failures[_status_of(error) or type(error).__name__] += 1
                self._note_pushback(html_content, error, context_msg)
                if validate_html and _status_of(error) == 404:
                    raise _PageMissingError(url)
            if html_content:
                logger.debug(f"[Direct] {context_msg} succeeded with curl_cffi")
            elif error:
                logger.debug(f"[Direct] {context_msg} curl_cffi failed, falling back to standard requests: {error}")
                self._pause_between_attempts(legacy_seconds=0)
        
        # Fall back to standard requests if curl_cffi failed or not available.
        # When the curl_cffi attempt already emitted a failure event, this
        # follow-up attempt may emit a second event for the same logical
        # request — that's intentional and gives the EMA two latency samples
        # in the rare double-attempt path; the success/failure ratio still
        # converges correctly because each attempt is its own observation.
        if not html_content:
            attempt_started = time.monotonic()
            html_content, error = self._do_request(
                url, headers, req_proxies, timeout=timeout,
                context_msg=f"Direct {context_msg}",
                session=session,
                proxy_name=proxy_name,
                report_health=should_report,
                defer_success_health=True,
            )
            success_elapsed_ms = int((time.monotonic() - attempt_started) * 1000)
            if error is not None:
                if not self.use_curl_cffi:
                    self.first_attempt_failures[_status_of(error) or type(error).__name__] += 1
                self._note_pushback(html_content, error, context_msg)
                if validate_html and _status_of(error) == 404:
                    raise _PageMissingError(url)
        
        if html_content:
            if not validate_html:
                success = error is None
                if success and should_report:
                    self._record_request_complete(
                        proxy_name, "success", success_elapsed_ms,
                    )
                return html_content, success, False

            # Check for IP ban page before any other inspection
            if self.is_ban_page(html_content):
                if should_report and error is None:
                    self._record_request_complete(
                        proxy_name, "failure", success_elapsed_ms,
                    )
                raise ProxyBannedError(
                    proxy_name=proxy_name or 'unknown',
                    reason='ban page detected',
                    html=html_content,
                )

            is_turnstile = _is_cf_challenge_page(html_content)
            if is_turnstile:
                logger.warning(f"[Direct] {context_msg} returned Cloudflare challenge page (size={len(html_content)} bytes)")
                return html_content, False, True
            success = error is None
            if success and should_report:
                self._record_request_complete(
                    proxy_name, "success", success_elapsed_ms,
                )
            return html_content, success, False
        return None, False, False
    
    def _process_html(self, url: str, html_content: Optional[str], req_proxies: Optional[Dict],
                      use_cookie: bool = False, session: Optional[requests.Session] = None,
                      from_cf_bypass: bool = False,
                      validate_html: bool = True) -> Optional[str]:
        """Process HTML content: check for Cloudflare and age verification.
        
        Args:
            url: Original URL that was fetched
            html_content: HTML content to process
            req_proxies: Proxy configuration
            use_cookie: Whether to use session cookie
            session: Optional custom session to use
            from_cf_bypass: If True, HTML was fetched via CF bypass service
        """
        if not html_content:
            return None

        if not validate_html:
            return html_content
        
        use_session = session or self.session
        headers = self.BROWSER_HEADERS.copy()
        if use_cookie and self.config.javdb_session_cookie:
            headers['Cookie'] = f'_jdb_session={self.config.javdb_session_cookie}'
        
        # Check for a Cloudflare challenge interstitial (managed challenge or
        # the older Turnstile page) — never a usable JavDB page.
        if _is_cf_challenge_page(html_content):
            logger.warning(f"Cloudflare challenge page detected for {url} (Size: {len(html_content)} bytes)")
            return None
        
        # Check for age verification modal.
        # Short-circuit on the raw class substring before paying for a full
        # BeautifulSoup parse — the age modal is absent on the vast majority
        # of pages once a session cookie is set, and this `in` test is a few
        # microseconds vs ~milliseconds for a fresh `html.parser` run.
        if 'modal is-active over18-modal' not in html_content:
            return html_content

        soup = BeautifulSoup(html_content, 'html.parser')
        age_modal = soup.find('div', class_='modal is-active over18-modal')

        if age_modal:
            # IMPORTANT: JavDB returns the full page content even with age modal present.
            # The age modal is just an overlay, the actual content (movie-list, video-detail)
            # is already in the HTML. We should NOT attempt to bypass age verification
            # as it would cause issues with curl_cffi (which doesn't share session with requests).
            #
            # Simply check if content is present and return as-is.
            movie_list = soup.find('div', class_=lambda x: x and 'movie-list' in x)
            if movie_list:
                logger.debug("Age verification modal detected but HTML already contains movie-list, using as-is")
                return html_content
            
            # Also check for detail page content (for /v/ pages)
            detail_content = soup.find('div', class_='video-detail')
            if detail_content:
                logger.debug("Age verification modal detected but HTML already contains video-detail, using as-is")
                return html_content
            
            # No movie-list or video-detail found - this might be a login redirect or other issue
            # Return HTML as-is; the caller will validate and handle appropriately
            logger.debug("Age verification modal detected but no movie-list/video-detail found - returning HTML as-is")
            return html_content
        
        return html_content
    
    def get_page(self, url: str, session: Optional[requests.Session] = None, use_cookie: bool = False,
                 use_proxy: bool = False, module_name: str = 'unknown', max_retries: int = 3,
                 use_cf_bypass: bool = False, validate_html: bool = True,
                 timeout: float = 30, session_cookie: Optional[str] = None,
                 keep_proxy: bool = False) -> Optional[str]:
        """
        Fetch a webpage with proper headers, age verification bypass, and proxy pool support.
        
        CF bypass is not enabled by default for initial requests. It is automatically
        tried during the fallback mechanism when direct requests fail.
        
        CF Bypass failure detection: HTML size < 1000 bytes AND contains 'fail' keyword
        
        Retry sequence on CF bypass failure:
          a. Retry current method (bypass)
          b. Without bypass, use current proxy
          c. Switch to another proxy, without bypass
          d. Use bypass with new proxy
        
        Service repository: https://github.com/sarperavci/CloudflareBypassForScraping
        
        Args:
            url: URL to fetch
            session: requests.Session object for connection reuse
            use_cookie: Whether to add session cookie
            use_proxy: Whether proxy is enabled
            module_name: Module name for proxy control ('spider', 'qbittorrent', 'pikpak', etc.)
            max_retries: Maximum number of retries with different proxies (only for proxy pool mode)
            use_cf_bypass: Whether to use CF bypass service (set by fallback mechanism)
            validate_html: Whether to apply JavDB-oriented ban/Turnstile/age checks
            session_cookie: Cookie for this call only, in place of the configured one
                (direct mode only; needs use_cookie)
            keep_proxy: Use the pool's current proxy instead of advancing to the
                next one, for a caller that rotates the pool itself
            
        Returns:
            HTML content as string, or None if failed
        """
        use_session = session or self.session
        self.last_site_challenge = False
        self.last_page_missing = False

        # Check if CF bypass is globally disabled
        effective_use_cf_bypass = use_cf_bypass and self.config.cf_bypass_enabled
        if use_cf_bypass and not self.config.cf_bypass_enabled:
            logger.debug(f"[CF Bypass] Globally disabled via CF_BYPASS_ENABLED=False")
        
        # Get initial proxy configuration
        proxies, use_proxy_pool_mode = self._get_proxies_config(module_name, use_proxy, keep_proxy)
        proxy_name = self.proxy_pool.get_current_proxy_name() if (use_proxy_pool_mode and self.proxy_pool) else "None"
        
        # Fail fast when proxy mode demands a proxy but all are in
        # cooldown/banned.  Without this guard the request falls through to a
        # direct (no-proxy) connection, exposing the real IP.
        if (use_proxy
                and self.config.proxy_mode in ('pool', 'single')
                and self.proxy_pool is not None
                and not use_proxy_pool_mode):
            raise ProxyExhaustedError(
                proxy_name=self.proxy_pool.get_current_proxy_name() or 'unknown',
                reason='all proxies in cooldown, refusing direct fallback',
            )
        
        # Determine the mode based on flags
        use_local_bypass = effective_use_cf_bypass and not use_proxy
        use_proxy_bypass = effective_use_cf_bypass and use_proxy
        
        if use_local_bypass:
            logger.debug(f"[{module_name}] Mode: Local CF Bypass only (127.0.0.1:{self.config.cf_bypass_service_port})")
        elif use_proxy_bypass:
            logger.debug(f"[{module_name}] Mode: Proxy + Proxy's CF Bypass (Proxy={proxy_name})")
        elif use_proxy:
            logger.debug(f"[{module_name}] Mode: Proxy only (no bypass, Proxy={proxy_name})")
        else:
            logger.debug(f"[{module_name}] Mode: Direct request (no proxy, no bypass)")
        
        try:
            # If CF bypass is enabled, use the new retry sequence
            if effective_use_cf_bypass:
                return self._get_page_with_cf_bypass(
                    url=url,
                    session=use_session,
                    use_cookie=use_cookie,
                    use_proxy=use_proxy,
                    module_name=module_name,
                    max_retries=max_retries,
                    proxies=proxies,
                    use_proxy_pool_mode=use_proxy_pool_mode,
                    proxy_name=proxy_name,
                    use_local_bypass=use_local_bypass,
                    use_proxy_bypass=use_proxy_bypass,
                    validate_html=validate_html,
                    timeout=timeout,
                )
            
            # Non-CF bypass mode: standard retry logic
            return self._get_page_direct(
                url=url,
                session=use_session,
                use_cookie=use_cookie,
                module_name=module_name,
                max_retries=max_retries,
                proxies=proxies,
                use_proxy_pool_mode=use_proxy_pool_mode,
                proxy_name=proxy_name,
                validate_html=validate_html,
                timeout=timeout,
                session_cookie=session_cookie,
            )
        except _PageMissingError:
            self.last_page_missing = True
            logger.info(f"[{module_name}] Page not found (404): {url}")
            return None
        except ProxyBannedError as e:
            logger.debug(f"[{module_name}] Proxy '{e.proxy_name}' banned: {e.reason}")
            if self.proxy_pool:
                self.proxy_pool.ban_proxy(e.proxy_name, e.reason)
            raise
    
    def _get_page_with_cf_bypass(self, url: str, session: requests.Session, use_cookie: bool,
                                  use_proxy: bool, module_name: str, max_retries: int,
                                  proxies: Optional[Dict], use_proxy_pool_mode: bool,
                                  proxy_name: str, use_local_bypass: bool, use_proxy_bypass: bool,
                                  validate_html: bool = True,
                                  timeout: float = 30) -> Optional[str]:
        """Handle page fetching with CF bypass enabled."""
        turnstile_detected = False
        _last_fallback_html = None
        log_ctx = self._log_ctx(module_name, proxy_name)
        
        # Check if using proxy+bypass mode but no proxy available
        if use_proxy_bypass and proxies is None:
            logger.error(f"{log_ctx} Proxy+CF Bypass mode but no proxy available. Cannot proceed.")
            return None
        
        # Step: Initial CF bypass attempt
        html_content, success, is_turnstile = self._fetch_with_cf_bypass(
            url, proxies, f"Proxy={proxy_name}",
            force_local=use_local_bypass, use_proxy_bypass=use_proxy_bypass, session=session,
            proxy_name=proxy_name, validate_html=validate_html
        )
        if html_content:
            _last_fallback_html = html_content
        if success:
            result = self._process_html(
                url, html_content, proxies, use_cookie, session,
                from_cf_bypass=True, validate_html=validate_html,
            )
            if result and len(result) >= 10000:
                if use_proxy_pool_mode and self.proxy_pool:
                    self.proxy_pool.mark_success()
                self.cf_bypass_failure_count = 0
                return result
            elif result:
                # A cookie-less request has its answer; the caller routes a
                # login wall to the logged-in worker rather than banning us.
                if not use_cookie and _is_login_page(result):
                    return result
                logger.warning(f"{log_ctx} Initial CF bypass returned small response ({len(result)} bytes), continuing to fallback")
        
        turnstile_detected = is_turnstile
        logger.warning(
            f"{log_ctx} CF Bypass initial attempt failed. "
            f"Starting fallback sequence (cooldown: {self.config.fallback_cooldown}s between steps)..."
        )
        # A usable small page means the bypass tier worked and the page itself is
        # short (a missing listing, say): the URL's fault, not this proxy's.
        # A Cloudflare block page is the exception: it is about this egress IP.
        bypass_answered = success and not _is_cf_block_page(html_content)
        if not bypass_answered:
            self.cf_bypass_failure_count += 1
        if is_turnstile:
            self._record_cf_event(proxy_name, site_wide=True)
        
        if self._is_deadline_exceeded():
            logger.debug(f"[{module_name}] Task deadline exceeded before fallback step (a)")
            if not use_cookie and _last_fallback_html and _is_login_page(_last_fallback_html):
                return _last_fallback_html
            return None

        # Cooldown before entering fallback
        if self.config.fallback_cooldown > 0:
            logger.debug(f"[{module_name}] Fallback cooldown: {self.config.fallback_cooldown}s before step (a)")
            self._pause_between_attempts(legacy_seconds=self.config.fallback_cooldown)
        
        # Step (a): Retry CF bypass (one more attempt)
        logger.debug(f"[{module_name}] Fallback step (a): Retry CF bypass")
        html_content, success, is_turnstile = self._fetch_with_cf_bypass(
            url, proxies, f"Retry Proxy={proxy_name}",
            force_local=use_local_bypass, use_proxy_bypass=use_proxy_bypass, session=session,
            proxy_name=proxy_name, validate_html=validate_html
        )
        bypass_answered = success and not _is_cf_block_page(html_content)
        if html_content:
            _last_fallback_html = html_content
        if success:
            result = self._process_html(
                url, html_content, proxies, use_cookie, session,
                from_cf_bypass=True, validate_html=validate_html,
            )
            if result and len(result) >= 10000:
                if use_proxy_pool_mode and self.proxy_pool:
                    self.proxy_pool.mark_success()
                self.cf_bypass_failure_count = 0
                return result
            elif result:
                logger.warning(f"{log_ctx} Step (a) returned small response ({len(result)} bytes), continuing to next step")
        
        if is_turnstile:
            self._record_cf_event(proxy_name, site_wide=True)
        turnstile_detected = turnstile_detected or is_turnstile
        
        # Refresh bypass cache between step (a) and (b) if turnstile detected
        if turnstile_detected:
            logger.info(f"[{module_name}] Turnstile detected, refreshing bypass cache...")
            if self.config.fallback_cooldown > 0:
                self._pause_between_attempts(legacy_seconds=self.config.fallback_cooldown)
            self.refresh_bypass_cache(url, proxies, force_local=use_local_bypass, session=session)
            turnstile_detected = False
        
        # Step (b): Try direct (no bypass) with current proxy (only if using proxy)
        # Skip when max_retries <= 1 (caller handles direct fallback externally)
        if self._is_deadline_exceeded():
            logger.debug(f"[{module_name}] Task deadline exceeded before fallback step (b)")
            if not use_cookie and _last_fallback_html and _is_login_page(_last_fallback_html):
                return _last_fallback_html
            return None
        if max_retries > 1 and use_proxy and proxies:
            if self.config.fallback_cooldown > 0:
                logger.debug(f"[{module_name}] Fallback cooldown: {self.config.fallback_cooldown}s before step (b)")
                self._pause_between_attempts(legacy_seconds=self.config.fallback_cooldown)
            
            logger.debug(f"[{module_name}] Fallback step (b): Direct request with current proxy (no bypass)")
            html_content, success, is_turnstile = self._fetch_direct(
                url, proxies, f"Proxy={proxy_name}", use_cookie, session,
                proxy_name=proxy_name, validate_html=validate_html,
                timeout=timeout,
            )
            if html_content:
                _last_fallback_html = html_content
            if success:
                result = self._process_html(
                    url, html_content, proxies, use_cookie, session,
                    validate_html=validate_html,
                )
                if result and len(result) >= 10000:
                    if use_proxy_pool_mode and self.proxy_pool:
                        self.proxy_pool.mark_success()
                    return result
            if is_turnstile:
                self._record_cf_event(proxy_name, site_wide=True)
            turnstile_detected = turnstile_detected or is_turnstile
        
        # Step (c) & (d): Try other proxies if in pool mode
        # Skip when max_retries <= 1 (caller handles proxy cycling externally)
        if max_retries > 1 and use_proxy and use_proxy_pool_mode and self.proxy_pool and self.config.proxy_mode == 'pool':
            max_proxy_switches = min(self.proxy_pool.get_proxy_count() - 1, 5)
            
            for switch_count in range(max_proxy_switches):
                if self._is_deadline_exceeded():
                    logger.debug(f"[{module_name}] Task deadline exceeded during proxy switch loop")
                    break
                if self.config.fallback_cooldown > 0:
                    logger.debug(f"[{module_name}] Fallback cooldown: {self.config.fallback_cooldown}s before switching proxy")
                    self._pause_between_attempts(legacy_seconds=self.config.fallback_cooldown)
                
                # Switch to next proxy
                switched = self.proxy_pool.mark_failure_and_switch()
                if not switched:
                    logger.warning(f"[{module_name}] No more proxies available in pool")
                    break
                
                proxies = self.proxy_pool.get_current_proxy()
                proxy_name = self.proxy_pool.get_current_proxy_name()
                log_ctx = self._log_ctx(module_name, proxy_name)
                
                # Step (c): Try direct with new proxy
                logger.debug(f"[{module_name}] Fallback step (c): Direct request with new proxy={proxy_name} (no bypass)")
                html_content, success, is_turnstile = self._fetch_direct(
                    url, proxies, f"Proxy={proxy_name}", use_cookie, session,
                    proxy_name=proxy_name, validate_html=validate_html,
                    timeout=timeout,
                )
                if html_content:
                    _last_fallback_html = html_content
                if success:
                    result = self._process_html(
                        url, html_content, proxies, use_cookie, session,
                        validate_html=validate_html,
                    )
                    if result and len(result) >= 10000:
                        self.proxy_pool.mark_success()
                        return result
                if is_turnstile:
                    self._record_cf_event(proxy_name, site_wide=True)
                turnstile_detected = turnstile_detected or is_turnstile
                
                if self.config.fallback_cooldown > 0:
                    logger.debug(f"[{module_name}] Fallback cooldown: {self.config.fallback_cooldown}s before step (d)")
                    self._pause_between_attempts(legacy_seconds=self.config.fallback_cooldown)
                
                # Step (d): Try CF bypass with new proxy
                logger.debug(f"[{module_name}] Fallback step (d): CF bypass with new proxy={proxy_name}")
                html_content, success, is_turnstile = self._fetch_with_cf_bypass(
                    url, proxies, f"Proxy={proxy_name}", force_local=False,
                    use_proxy_bypass=True, session=session,
                    proxy_name=proxy_name, validate_html=validate_html
                )
                bypass_answered = success and not _is_cf_block_page(html_content)
                if html_content:
                    _last_fallback_html = html_content
                if success:
                    result = self._process_html(
                        url, html_content, proxies, use_cookie, session,
                        from_cf_bypass=True, validate_html=validate_html,
                    )
                    if result and len(result) >= 10000:
                        self.proxy_pool.mark_success()
                        self.cf_bypass_failure_count = 0
                        return result
                    elif result:
                        logger.warning(f"{log_ctx} Step (d) returned small response ({len(result)} bytes), continuing to next proxy")
                
                if is_turnstile:
                    self._record_cf_event(proxy_name, site_wide=True)
                turnstile_detected = turnstile_detected or is_turnstile
                
                # Refresh bypass cache after step (d) if turnstile detected
                if turnstile_detected:
                    logger.info(f"[{module_name}] Turnstile detected after step (d), refreshing bypass cache for proxy={proxy_name}...")
                    if self.config.fallback_cooldown > 0:
                        self._pause_between_attempts(legacy_seconds=self.config.fallback_cooldown)
                    self.refresh_bypass_cache(url, proxies, force_local=False, session=session)
                    turnstile_detected = False
        
        # All fallbacks failed
        logger.error(f"{log_ctx} All CF bypass fallback attempts exhausted for {url}")

        # P0-2: Before recording a CF event, check if the last response was
        # actually a maintenance or login page — those are site-wide issues,
        # not proxy-specific CF blocks.
        if _last_fallback_html:
            if _is_cf_challenge_page(_last_fallback_html):
                # Every egress IP sees the same challenge, so banning this
                # proxy removes capacity without removing the problem. The
                # pacing events already fired during the cascade; what we skip
                # here is the ProxyBannedError below.
                self.last_site_challenge = True
                logger.warning(
                    f"{log_ctx} Last response is a Cloudflare challenge page — "
                    "site-wide block, not a proxy fault; skipping ban accounting"
                )
                return None
            if _is_maintenance_page(_last_fallback_html):
                logger.warning(
                    f"{log_ctx} Last response appears to be a maintenance page — "
                    "skipping CF event recording (site-wide issue, not proxy-specific)"
                )
                return None
            if _is_login_page(_last_fallback_html):
                if not use_cookie:
                    return _last_fallback_html
                logger.warning(
                    f"{log_ctx} Last response appears to be a login page — "
                    "skipping CF event recording (session issue, not proxy-specific)"
                )
                return None

        # A bypass service that isn't reachable is a fault of that host's
        # bypass tier, not of the proxy's ability to relay traffic. Charging it
        # to the proxy bans it — and, through the coordinator, for days — so it
        # stays banned long after the service is restarted. The proxy keeps
        # serving direct requests; only its bypass is skipped.
        if self._bypass_is_unreachable(
            self._bypass_cache_key(
                self._get_bypass_ip(proxies, use_local_bypass)
            )
        ):
            logger.warning(
                f"{log_ctx} Bypass service is unreachable on this host — "
                "skipping ban accounting (proxy fault not established)"
            )
            return None

        # A direct fetch after that answer can still return a block page.
        if bypass_answered and not _is_cf_block_page(_last_fallback_html):
            logger.warning(
                f"{log_ctx} Bypass answered with a small page — "
                "skipping ban accounting (URL-specific, proxy fault not established)"
            )
            return None

        self.cf_bypass_failure_count += 1
        self._record_cf_event(proxy_name)
        if self.cf_bypass_failure_count >= self.config.cf_bypass_ban_threshold:
            logger.error(
                f"{log_ctx} CF Bypass has failed {self.cf_bypass_failure_count} "
                "consecutive times — treating proxy as banned."
            )
            raise ProxyBannedError(
                proxy_name=proxy_name,
                reason=f"CF bypass failed {self.cf_bypass_failure_count} consecutive times",
            )
        if self.cf_bypass_failure_count >= self.config.cf_bypass_max_failures:
            logger.error(
                f"{log_ctx} CF Bypass has failed {self.cf_bypass_failure_count} times. "
                "Service may not be working properly."
            )
        return None
    
    def _get_page_direct(self, url: str, session: requests.Session, use_cookie: bool,
                          module_name: str, max_retries: int, proxies: Optional[Dict],
                          use_proxy_pool_mode: bool, proxy_name: str,
                          validate_html: bool = True,
                          timeout: float = 30,
                          session_cookie: Optional[str] = None) -> Optional[str]:
        """Handle page fetching without CF bypass (direct mode)."""
        retry_count = 0
        last_proxy = None
        is_turnstile = False
        log_ctx = self._log_ctx(module_name, proxy_name)
        
        while retry_count < max_retries:
            # The same address again (a pool of one "switches" to itself): wait,
            # which also counts the request.  A challenge has waited already.
            if proxy_name == last_proxy and not is_turnstile:
                self._pause_between_attempts(legacy_seconds=0)
            last_proxy = proxy_name
            logger.debug(f"Fetching URL: {url} (attempt {retry_count + 1}/{max_retries})")
            if proxies:
                logger.debug(f"Using proxies: {mask_proxies(proxies)}")
            
            html_content, success, is_turnstile = self._fetch_direct(
                url, proxies, f"Proxy={proxy_name}" if proxies else "No proxy", 
                use_cookie, session, proxy_name=proxy_name,
                validate_html=validate_html,
                timeout=timeout,
                session_cookie=session_cookie,
            )
            
            if success:
                if use_proxy_pool_mode and self.proxy_pool:
                    self.proxy_pool.mark_success()
                
                result = self._process_html(
                    url, html_content, proxies, use_cookie, session,
                    validate_html=validate_html,
                )
                if result and len(result) >= 10000:
                    return result
                elif result:
                    if '/v/' in url:
                        # A login wall is an answer, not a failure: returning
                        # None here counted it toward the caller's soft-ban.
                        if _is_login_page(result):
                            return result
                        logger.warning(f"{log_ctx} Small response for detail page ({len(result)} bytes): {result[:120]!r}, retrying...")
                    else:
                        return result
            
            if is_turnstile:
                # The penalty tracker is a pacing signal (back off while CF is
                # pushing back), so it still fires. What a challenge must NOT
                # do is get this proxy banned — locally via
                # last_site_challenge, or cross-runner via the coordinator,
                # which site_wide=True routes around.
                self.last_site_challenge = True
                self._record_cf_event(proxy_name, site_wide=True)
                if retry_count < max_retries - 1:
                    logger.warning(f"[{module_name}] Cloudflare challenge detected, waiting {self.config.cf_turnstile_cooldown}s before retry...")
                    self._pause_between_attempts(legacy_seconds=self.config.cf_turnstile_cooldown)
                else:
                    logger.warning(f"[{module_name}] Cloudflare challenge detected, no retries remaining")
            
            # A challenge skips the proxy switch entirely: mark_failure_and_switch()
            # charges a failure to the pool (PROXY_POOL_MAX_FAILURES → ban), and
            # the next proxy would get the same challenge anyway. Retrying the
            # same proxy after the cooldown is both cheaper and honest.
            if (not is_turnstile
                    and use_proxy_pool_mode
                    and self.proxy_pool
                    and retry_count < max_retries - 1):
                switched = self.proxy_pool.mark_failure_and_switch()
                if switched:
                    proxies = self.proxy_pool.get_current_proxy()
                    proxy_name = self.proxy_pool.get_current_proxy_name()
                    log_ctx = self._log_ctx(module_name, proxy_name)
                    logger.info(f"{log_ctx} Switched to proxy: {proxy_name}, retrying...")
                    retry_count += 1
                    continue
                else:
                    logger.error(f"{log_ctx} Failed to switch proxy, no more proxies available")
                    break
            else:
                retry_count += 1
        
        return None
    
    def reset_cf_bypass_state(self):
        """Reset CF bypass failure counters."""
        self.cf_bypass_failure_count = 0
        self.cf_bypass_force_refresh = False


def create_request_handler_from_config(proxy_pool=None, **config_kwargs) -> RequestHandler:
    """
    Create a RequestHandler instance from configuration.
    
    Args:
        proxy_pool: Optional ProxyPool instance
        **config_kwargs: Configuration parameters for RequestConfig
    
    Returns:
        Configured RequestHandler instance
    """
    config = RequestConfig(**config_kwargs)
    return RequestHandler(proxy_pool=proxy_pool, config=config)


class ProxyHelper:
    """
    Helper class for proxy-related operations.
    
    This class provides static methods for modules that need proxy support
    but don't require the full RequestHandler functionality (like CF bypass).
    
    Usage:
        from javdb.infra.request import ProxyHelper
        
        helper = ProxyHelper(proxy_pool, proxy_modules=['qbittorrent'])
        proxies = helper.get_proxies_dict('qbittorrent', use_proxy=True)
    """
    
    def __init__(self, proxy_pool=None, proxy_modules: Optional[list] = None,
                 proxy_mode: str = 'pool', proxy_http: Optional[str] = None,
                 proxy_https: Optional[str] = None):
        """
        Initialize ProxyHelper.
        
        Args:
            proxy_pool: ProxyPool instance for proxy management
            proxy_modules: List of module names that should use proxy, or ['all']
            proxy_mode: Proxy mode ('single' or 'pool')
            proxy_http: Legacy HTTP proxy URL
            proxy_https: Legacy HTTPS proxy URL
        """
        self.proxy_pool = proxy_pool
        self.proxy_modules = proxy_modules if proxy_modules is not None else ['spider']
        self.proxy_mode = proxy_mode
        self.proxy_http = proxy_http
        self.proxy_https = proxy_https
    
    def should_use_proxy_for_module(self, module_name: str, use_proxy_flag: Optional[bool]) -> bool:
        """
        Check if a specific module should use proxy based on configuration.
        
        Args:
            module_name: Name of the module (e.g., 'qbittorrent', 'pikpak')
            use_proxy_flag: Proxy override: True=force on, False=force off, None=auto
        
        Returns:
            bool: True if the module should use proxy, False otherwise
        """
        return should_proxy_module(
            module_name, use_proxy_flag, self.proxy_modules,
            proxy_mode=self.proxy_mode,
        )
    
    def get_proxies_dict(self, module_name: str, use_proxy_flag: Optional[bool]) -> Optional[Dict[str, str]]:
        """
        Get proxies dictionary for requests if module should use proxy.
        
        Args:
            module_name: Name of the module
            use_proxy_flag: Proxy override: True=force on, False=force off, None=auto
        
        Returns:
            dict or None: Proxies dictionary for requests, or None
        """
        if not self.should_use_proxy_for_module(module_name, use_proxy_flag):
            return None
        
        # Try proxy pool first (both pool and single modes)
        if self.proxy_mode in ('pool', 'single') and self.proxy_pool is not None:
            proxies = self.proxy_pool.get_current_proxy()
            if proxies:
                proxy_name = self.proxy_pool.get_current_proxy_name()
                logger.debug(f"[{module_name}] Using proxy mode '{self.proxy_mode}' - Current proxy: {proxy_name}")
            else:
                logger.warning(f"[{module_name}] Proxy mode '{self.proxy_mode}' enabled but no proxy available")
            return proxies
        
        # Fallback to legacy PROXY_HTTP/PROXY_HTTPS
        if not (self.proxy_http or self.proxy_https):
            return None
        
        proxies = {}
        if self.proxy_http:
            proxies['http'] = self.proxy_http
        if self.proxy_https:
            proxies['https'] = self.proxy_https
        
        logger.debug(f"[{module_name}] Using single proxy: {mask_proxies(proxies)}")
        return proxies
    
    def get_current_proxy_name(self) -> str:
        """Get the name of current active proxy."""
        if self.proxy_pool is not None:
            return self.proxy_pool.get_current_proxy_name()
        return "Legacy-Proxy" if (self.proxy_http or self.proxy_https) else "None"
    
    def mark_success(self):
        """Mark the current proxy as successful."""
        if self.proxy_pool is not None:
            self.proxy_pool.mark_success()
    
    def mark_failure_and_switch(self) -> bool:
        """Mark current proxy as failed and switch to next available proxy."""
        if self.proxy_pool is not None:
            return self.proxy_pool.mark_failure_and_switch()
        return False
    
    def get_statistics(self) -> Dict:
        """Get statistics about proxy pool usage."""
        if self.proxy_pool is not None:
            return self.proxy_pool.get_statistics()
        return {
            'total_proxies': 1 if (self.proxy_http or self.proxy_https) else 0,
            'available_proxies': 1 if (self.proxy_http or self.proxy_https) else 0,
            'in_cooldown': 0,
            'no_proxy_mode': False,
            'proxies': []
        }


def create_proxy_helper_from_config(proxy_pool=None, proxy_modules=None, proxy_mode='pool',
                                     proxy_http=None, proxy_https=None) -> ProxyHelper:
    """
    Create a ProxyHelper instance from configuration.
    
    Args:
        proxy_pool: Optional ProxyPool instance
        proxy_modules: List of module names that should use proxy
        proxy_mode: Proxy mode ('single' or 'pool')
        proxy_http: Legacy HTTP proxy URL
        proxy_https: Legacy HTTPS proxy URL
    
    Returns:
        Configured ProxyHelper instance
    """
    return ProxyHelper(
        proxy_pool=proxy_pool,
        proxy_modules=proxy_modules,
        proxy_mode=proxy_mode,
        proxy_http=proxy_http,
        proxy_https=proxy_https
    )
