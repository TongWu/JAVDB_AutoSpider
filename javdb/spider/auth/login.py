#!/usr/bin/env python3
"""
JavDB Auto Login Script

Automatically logs into JavDB and extracts the session cookie.
Updates config.py with the new session cookie.

Uses RequestHandler with curl_cffi for Cloudflare bypass via TLS fingerprint
impersonation. Falls back to CF bypass service warming if direct requests
are blocked by Cloudflare Turnstile.

Usage:
    python3 -m apps.cli.login
    
Requirements:
    - JAVDB_USERNAME and JAVDB_PASSWORD must be set in config.py
"""

import requests
import re
import sys
import os
import base64
import json
import time
import logging
import threading
from pathlib import Path
from bs4 import BeautifulSoup
from urllib.parse import urljoin, quote, urlparse

REPO_ROOT = Path(__file__).resolve().parents[3]
os.chdir(REPO_ROOT)
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Use the canonical logging stack — when imported in-tree, transitive
# imports usually have ``setup_logging`` already installed.  When the
# module is run as a standalone CLI we still want the compact console
# Formatter, so call ``setup_logging`` defensively here (it's a no-op
# when the root logger already has handlers).
try:
    from javdb.infra.logging import (
        get_logger,
        setup_logging,
    )
    setup_logging()
    logger = get_logger(__name__)
except ImportError:
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    logger = logging.getLogger(__name__)

# Import configuration
from javdb.infra.config import cfg
from javdb.infra.paths import atomic_write
from javdb.spider.auth import captcha_ocr

JAVDB_USERNAME = cfg('JAVDB_USERNAME', None)
JAVDB_PASSWORD = cfg('JAVDB_PASSWORD', None)
BASE_URL = cfg('BASE_URL', None)

# NOTE: the required-value check lives in main(), NOT at import time. Importing
# this module (e.g. from the proxy coordinator or unit tests) must never call
# sys.exit(); only the CLI entrypoint enforces that config is present.

GPT_API_KEY = cfg('GPT_API_KEY', None)
GPT_API_URL = cfg('GPT_API_URL', None)
GPT_API_AVAILABLE = bool(GPT_API_KEY and GPT_API_URL)

# Captcha-solving model config. Defaults chosen from a 720-attempt benchmark
# against JavDB's live captcha (see docs/handbook/en/self-hoster/javdb-login.md):
#   * qwen-vl-ocr — fastest + cheapest of the top accuracy tier, clean output.
#   * max_tokens 2000 — reasoning models burn 700-1700 tokens before emitting
#     an answer; the old value of 50 starved them and returned empty strings.
#     Non-reasoning models ignore the extra headroom, so this is model-agnostic.
CAPTCHA_MODEL = cfg('CAPTCHA_MODEL', 'qwen-vl-ocr')
CAPTCHA_MAX_TOKENS = cfg('CAPTCHA_MAX_TOKENS', 2000)

# Single-shot captcha accuracy is inherently low (~25% for the best models on
# JavDB's distorted captcha), so login relies on retries: p@n = 1-(1-p)^n.
# 8 retries lifts a 25% solver to ~90% login success.
LOGIN_MAX_RETRIES = cfg('LOGIN_MAX_RETRIES', 8)

PROXY_HTTP = cfg('PROXY_HTTP', None)
PROXY_HTTPS = cfg('PROXY_HTTPS', None)

CF_BYPASS_SERVICE_PORT = cfg('CF_BYPASS_SERVICE_PORT', 8000)
CF_BYPASS_ENABLED = cfg('CF_BYPASS_ENABLED', True)
CF_BYPASS_PORT_MAP = cfg('CF_BYPASS_PORT_MAP', {})
CF_BYPASS_VIA_PROXY = cfg('CF_BYPASS_VIA_PROXY', False)

PROXY_MODE = cfg('PROXY_MODE', 'pool')
PROXY_POOL = cfg('PROXY_POOL', [])
PROXY_MODULES = cfg('PROXY_MODULES', ['spider'])


# Import RequestHandler for Cloudflare bypass via curl_cffi TLS fingerprint
from javdb.infra.request import (
    BYPASS_CONNECT_TIMEOUT,
    BYPASS_READ_TIMEOUT,
    RequestConfig,
    RequestHandler,
)
from javdb.spider.html_validators import is_cf_challenge_page


# ---------------------------------------------------------------------------
# Cloudflare detection & bypass helpers
# ---------------------------------------------------------------------------

def _is_cloudflare_challenge(response):
    """
    Check if an HTTP response is a Cloudflare challenge page.

    Detects the managed-challenge interstitial, Turnstile interactive
    challenges, and 403 blocks.
    """
    if response.status_code == 403:
        server = ''
        if hasattr(response, 'headers'):
            server = response.headers.get('server', '').lower()
        if 'cloudflare' in server:
            return True
        text = getattr(response, 'text', '')
        if any(kw in text.lower() for kw in ['cloudflare', 'cf-browser-verification', 'turnstile']):
            return True

    # Share the fetch layer's predicate rather than keeping a second copy: the
    # local one required 'Security Verification' AND 'turnstile', which the
    # managed-challenge page javdb switched to in 2026-08 carries neither of
    # (see BFR-024), so login could not see the wall the spider was hitting.
    return is_cf_challenge_page(getattr(response, 'text', ''))


def _create_handler():
    """Create a RequestHandler instance configured for login."""
    from javdb.spider.runtime.sleep import movie_sleep_mgr as _mgr
    _cd = _mgr.get_cooldown()
    config = RequestConfig(
        base_url=BASE_URL,
        cf_bypass_service_port=CF_BYPASS_SERVICE_PORT,
        cf_bypass_port_map=CF_BYPASS_PORT_MAP,
        cf_bypass_enabled=CF_BYPASS_ENABLED,
        cf_bypass_via_proxy=CF_BYPASS_VIA_PROXY,
        cf_turnstile_cooldown=_cd,
        fallback_cooldown=_cd,
        proxy_http=PROXY_HTTP,
        proxy_https=PROXY_HTTPS,
        proxy_mode=PROXY_MODE,
        proxy_modules=PROXY_MODULES,
    )
    return RequestHandler(config=config)


def _attempt_cf_warmup(handler, url, proxies=None):
    """
    Use CF bypass service to solve the Cloudflare challenge for the current IP.
    
    After the bypass service solves Turnstile, subsequent requests from the
    same IP may pass Cloudflare without an interactive challenge.
    """
    if not handler.config.cf_bypass_enabled:
        logger.info("CF bypass service is disabled in config, skipping warmup")
        return False

    proxy_ip = None
    if proxies:
        proxy_url = proxies.get('https') or proxies.get('http')
        if proxy_url:
            proxy_ip = RequestHandler.extract_ip_from_proxy_url(proxy_url)

    bypass_base_url = handler.get_cf_bypass_service_url(proxy_ip)
    encoded_url = quote(url, safe='')
    bypass_url = f"{bypass_base_url}/html?url={encoded_url}"

    # Under CF_BYPASS_VIA_PROXY the URL above is http://127.0.0.1:<port>, which
    # only resolves to the bypass service when the request is tunnelled through
    # the proxy. Dialling it directly reaches the runner's own loopback, where
    # nothing listens — so the warmup always failed once that flag was turned
    # on, and blocked for the full timeout doing it.
    bypass_proxies = handler._build_bypass_proxies(proxies, proxy_ip)

    try:
        logger.info("Attempting CF bypass warmup via bypass service...")
        warmup_resp = requests.get(
            bypass_url, proxies=bypass_proxies,
            timeout=(BYPASS_CONNECT_TIMEOUT, BYPASS_READ_TIMEOUT),
        )
        if warmup_resp.status_code == 200 and len(warmup_resp.content) > 1000:
            logger.info(f"CF bypass warmup successful ({len(warmup_resp.content)} bytes)")
            return True
        logger.warning(f"CF bypass warmup returned insufficient response "
                       f"(status={warmup_resp.status_code}, size={len(warmup_resp.content)})")
        return False
    except Exception as e:
        logger.warning(f"CF bypass warmup failed: {e}")
        return False


def _fetch_cf_clearance(handler, url, proxies=None):
    """Ask the proxy's bypass service for Cloudflare cookies + its User-Agent.

    CloudflareBypassForScraping's ``/cookies?url=`` solves the challenge from the
    proxy host (same egress IP) and returns ``{"cookies": {...}, "user_agent": ...}``.
    cf_clearance is bound to IP + User-Agent, so both are reused for the retry.
    Returns ``({'cf_clearance': value}, user_agent)``, or ``None`` on any
    failure or malformed reply (including a missing User-Agent). Only cf_clearance is kept: other cookies the
    service saw (e.g. an anonymous _jdb_session) must not enter the login session.
    """
    if not handler.config.cf_bypass_enabled:
        return None
    proxy_url = (proxies or {}).get('https') or (proxies or {}).get('http')
    proxy_ip = RequestHandler.extract_ip_from_proxy_url(proxy_url) if proxy_url else None
    bypass_url = f"{handler.get_cf_bypass_service_url(proxy_ip)}/cookies?url={quote(url, safe='')}"
    try:
        resp = requests.get(bypass_url, proxies=handler._build_bypass_proxies(proxies, proxy_ip),
                            timeout=(BYPASS_CONNECT_TIMEOUT, BYPASS_READ_TIMEOUT))
        data = resp.json() if resp.status_code == 200 else {}
    except Exception as e:  # noqa: BLE001 - best-effort; the caller stops retrying
        logger.warning(f"CF clearance fetch failed: {e}")
        return None
    cookies = data.get('cookies') if isinstance(data, dict) else None
    clearance = cookies.get('cf_clearance') if isinstance(cookies, dict) else None
    user_agent = data.get('user_agent') if isinstance(data, dict) else None
    # cf_clearance is bound to the service's User-Agent: without that UA it is useless.
    if not (isinstance(clearance, str) and clearance and isinstance(user_agent, str) and user_agent):
        logger.warning(f"CF clearance fetch returned no usable cf_clearance/User-Agent (status={resp.status_code})")
        return None
    return {'cf_clearance': clearance}, user_agent


def _build_proxies_from_config():
    """Build ``(proxies, proxy_name)`` from config settings for standalone usage.

    ``proxy_name`` names the proxy the login runs through; it is published to
    the GlobalLoginState DO so other runners know which proxy carried the
    session. ``DIRECT_LOGIN_PROXY_NAME`` is used when no proxy is configured.
    """
    from javdb.spider.fetch.session import DIRECT_LOGIN_PROXY_NAME

    # Honour modular proxy control like the rest of the system: if 'spider' is
    # not configured to use a proxy (or proxy mode is disabled), log in direct
    # instead of forcing PROXY_HTTP/PROXY_POOL.
    from javdb.proxy.policy import should_proxy_module

    if not should_proxy_module(
        'spider', None, PROXY_MODULES, proxy_mode=PROXY_MODE,
    ):
        return None, DIRECT_LOGIN_PROXY_NAME

    try:
        from javdb.spider.fetch.session import resolve_login_proxy_endpoints

        named_proxies, named_nm = resolve_login_proxy_endpoints()
        if named_proxies:
            logger.info(f"Using LOGIN_PROXY_NAME proxy for login: {named_nm}")
            return named_proxies, named_nm
    except ImportError:
        pass

    if PROXY_HTTP or PROXY_HTTPS:
        proxies = {}
        if PROXY_HTTP:
            proxies['http'] = PROXY_HTTP
        if PROXY_HTTPS:
            proxies['https'] = PROXY_HTTPS
        # The runtime names this config "Legacy-Proxy" (state.py / context.py),
        # so publish under that name so CI workers can match the snapshot.
        return proxies, 'Legacy-Proxy'

    if PROXY_POOL and len(PROXY_POOL) > 0:
        first = PROXY_POOL[0]
        proxies = {}
        if first.get('http'):
            proxies['http'] = first['http']
        if first.get('https'):
            proxies['https'] = first['https']
        if proxies:
            proxy_name = first.get('name') or ''
            if not proxy_name:
                logger.warning(
                    "First PROXY_POOL entry has no 'name' — the published "
                    "cookie will not bind to a CI worker. Add 'name' to the "
                    "pool entry or set LOGIN_PROXY_NAME to a named proxy.",
                )
                return proxies, DIRECT_LOGIN_PROXY_NAME
            logger.info(f"Using first proxy from pool: {proxy_name}")
            return proxies, proxy_name

    return None, DIRECT_LOGIN_PROXY_NAME


# ---------------------------------------------------------------------------
# CSRF / captcha helpers
# ---------------------------------------------------------------------------

def extract_csrf_token(html_content):
    """Extract CSRF token from login page"""
    soup = BeautifulSoup(html_content, 'html.parser')

    csrf_meta = soup.find('meta', attrs={'name': 'csrf-token'})
    if csrf_meta and csrf_meta.get('content'):
        return csrf_meta.get('content')

    csrf_input = soup.find('input', attrs={'name': 'authenticity_token'})
    if csrf_input and csrf_input.get('value'):
        return csrf_input.get('value')

    return None


def find_captcha_url(soup):
    """Return the absolute captcha image URL on the login page, or None.

    JavDB's auth panel (2026-11) renders ``<img class="auth-captcha-image">``
    with no ``src``; its Stimulus controller sets
    ``src = data-auth-captcha-url-value + '?t=' + Date.now()`` client-side.
    The ``_rucaptcha`` input is the reliable marker that a captcha is required.
    """
    if not soup.find('input', attrs={'name': '_rucaptcha'}):
        return None
    img = soup.find('img', class_='auth-captcha-image')
    if img and img.get('src'):
        return urljoin(BASE_URL, img.get('src'))
    panel = soup.find(attrs={'data-auth-captcha-url-value': True})
    base = panel.get('data-auth-captcha-url-value') if panel else '/rucaptcha/'
    return urljoin(BASE_URL, f"{base}?t={int(time.time() * 1000)}")


def find_signin_action(soup):
    """Return the sign-in form's POST path (``/auth/signin`` on the 2026-11 page)."""
    form = soup.find('form', attrs={'data-auth-view': 'signin'})
    return (form.get('action') if form else None) or '/auth/signin'


def parse_signin_response(response):
    """Map the JSON sign-in reply to ``(ok, message)``; ``None`` if unrecognised.

    The endpoint answers ``{"ok": true, "redirect_to": ...}`` on success and
    HTTP 422 ``{"ok": false, "errors": {"captcha"|"base"|...: msg}}`` on
    failure. The captcha message keeps the ``captcha`` keyword so
    ``login_with_retry`` retries it with a fresh image.
    """
    try:
        data = response.json()  # HTML (e.g. an error page) raises ValueError
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get('ok'), bool):
        return None
    if data['ok']:
        if not 200 <= response.status_code < 300:
            return None
        return True, "Login successful"
    errors = data.get('errors') or {}
    if not isinstance(errors, dict):
        return None
    if 'captcha' in errors:
        return False, f"Login failed: Incorrect captcha code (验证码错误): {errors['captcha']}"
    detail = '; '.join(f"{k}: {v}" for k, v in errors.items()) or data.get('message') or data.get('code')
    return False, f"Login failed: {detail or 'unknown error'}"


def save_captcha_image(image_data, filename='captcha.png'):
    """Save captcha image to file"""
    try:
        with open(filename, 'wb') as f:
            f.write(image_data)
        return True
    except Exception as e:
        logger.warning(f"Could not save captcha image: {e}")
        return False


def _sanitize_captcha_answer(raw):
    """Normalise a raw model reply into a submittable captcha string.

    Vision models occasionally wrap the answer in markdown code fences or
    quotes (e.g. ``` ```abcde``` ```), add stray whitespace, or vary the
    case. JavDB's rucaptcha comparison is case-sensitive against a
    lowercase code, so we strip wrappers, keep the first alphanumeric run,
    and lowercase it. Returns '' when nothing usable remains.
    """
    if not raw:
        return ""
    text = raw.strip().replace("`", "").strip().strip("'\"").strip()
    match = re.search(r"[A-Za-z0-9]+", text)
    return match.group(0).lower() if match else ""


def solve_captcha_with_ai(image_data, proxies=None):
    """
    Solve a captcha image via the configured vision model (CAPTCHA_MODEL).

    Args:
        image_data: Raw image bytes
        proxies: Optional proxy dict for requests (e.g., {'http': '...', 'https': '...'})

    Returns:
        str: Captcha code or None if failed
    """
    if not GPT_API_AVAILABLE:
        logger.warning("GPT API not configured, skipping AI captcha solving")
        return None

    try:
        logger.info("Calling AI API to solve captcha...")

        image_base64 = base64.b64encode(image_data).decode('utf-8')

        image_type = "image/png"
        if image_data[:3] == b'\xff\xd8\xff':
            image_type = "image/jpeg"
        elif image_data[:4] == b'\x89PNG':
            image_type = "image/png"
        elif image_data[:4] == b'GIF8':
            image_type = "image/gif"

        prompt = (
            "This image is a CAPTCHA. Output only the characters shown in it, "
            "as one continuous string with no spaces, no line breaks, and no "
            "extra text."
        )

        payload = {
            "model": CAPTCHA_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{image_type};base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": CAPTCHA_MAX_TOKENS
        }
        # Qwen3.x hybrid-thinking models think by default (~600 output tokens for
        # a 4-char answer). Other models (qwen-vl-ocr, OpenAI-style endpoints) can
        # reject the unknown param with a 400, so only send it to qwen3*.
        if CAPTCHA_MODEL.lower().startswith("qwen3"):
            payload["enable_thinking"] = False

        headers = {
            'Authorization': f'Bearer {GPT_API_KEY}',
            'Content-Type': 'application/json'
        }

        response = requests.post(
            GPT_API_URL,
            headers=headers,
            data=json.dumps(payload),
            timeout=60,
            proxies=proxies
        )

        if response.status_code == 200:
            result = response.json()
            if 'choices' in result and len(result['choices']) > 0:
                choice = result['choices'][0]
                raw = choice.get('message', {}).get('content') or ''
                captcha_code = _sanitize_captcha_answer(raw)
                # A reasoning model whose max_tokens budget is consumed by
                # hidden reasoning returns finish_reason='length' with empty
                # visible content. Surface it so the operator raises
                # CAPTCHA_MAX_TOKENS instead of silently retrying forever.
                if not captcha_code:
                    if choice.get('finish_reason') == 'length':
                        logger.warning(
                            "AI returned empty content with finish_reason="
                            "'length' (model=%s). The max_tokens budget "
                            "(%d) was exhausted before any visible output — "
                            "raise CAPTCHA_MAX_TOKENS for reasoning models.",
                            CAPTCHA_MODEL, CAPTCHA_MAX_TOKENS,
                        )
                    else:
                        logger.warning("AI API returned empty captcha")
                    return None
                # Avoid INFO-logging the full captcha string: any operator
                # tailing logs gets a steady stream of solved-captcha tokens
                # that, while short-lived, are still a credential the AI
                # service produced specifically for this login attempt.
                # Length is enough for INFO-level correlation; the full
                # value is only emitted at DEBUG.
                logger.info("AI recognized captcha (length=%d)", len(captcha_code))
                logger.debug("AI captcha value: %s", captcha_code)
                return captcha_code
            logger.warning("AI API returned empty response")
            return None
        else:
            logger.warning(f"AI API request failed (status: {response.status_code})")
            try:
                error_info = response.json()
                logger.warning(f"Error: {error_info.get('error', {}).get('message', 'Unknown error')}")
            except Exception:
                pass
            return None

    except requests.Timeout:
        logger.warning("AI API request timed out")
        return None
    except Exception as e:
        logger.warning(f"Error calling AI API: {e}")
        return None


# Re-roll budget for the local solver. Both ddddocr models agree on ~15% of
# images, so 20 fetches yield a confident answer ~95% of the time; each fetch
# is a ~17KB GET (~0.5s) and does not consume a login attempt.
LOCAL_CAPTCHA_MAX_FETCHES = 20


def _save_captcha_for_debug(image_data):
    # P1: write the captcha image into the OS temp directory
    # instead of the current working directory. Previously this
    # landed as ``javdb_captcha.png`` in whatever folder the CLI
    # was launched from — usually the repo root — which polluted
    # ``git status`` and, if forgotten, could have been committed.
    import tempfile
    captcha_dir = os.environ.get(
        "JAVDB_CAPTCHA_DIR"
    ) or tempfile.gettempdir()
    try:
        os.makedirs(captcha_dir, exist_ok=True)
    except OSError:
        captcha_dir = tempfile.gettempdir()
    save_captcha_image(image_data, os.path.join(captcha_dir, 'javdb_captcha.png'))


# curl_cffi's exceptions do not subclass requests.RequestException, so a proxy
# that refuses or drops the connection must be caught explicitly (ADR-063: it
# classifies as ``transport`` and moves the sweep to the next candidate).
try:
    from curl_cffi.requests.exceptions import RequestException as _CurlRequestException
    _NETWORK_ERRORS = (requests.RequestException, _CurlRequestException)
except ImportError:  # curl_cffi is optional
    _NETWORK_ERRORS = (requests.RequestException,)


def get_captcha_from_user(captcha_url, session, headers, use_auto_solve=True, proxies=None):
    """
    Download the captcha image and solve it.

    Prefers the local ddddocr solver (``captcha_ocr``): every GET of the
    captcha URL issues a new code bound to the session, so the image is
    re-fetched until both models agree. Only the LAST fetched image's code is
    valid, so any answer returned belongs to that image. Falls back to the AI
    solver (on the last image) when ddddocr is missing or never produced a
    5-letter answer.

    Works with both ``requests.Session`` and ``curl_cffi.requests.Session``.
    """
    try:
        use_local = use_auto_solve and captcha_ocr.available()
        fetches = LOCAL_CAPTCHA_MAX_FETCHES if use_local else 1
        image = None
        logger.info("Fetching captcha image...")
        for attempt in range(1, fetches + 1):
            captcha_response = session.get(captcha_url, headers=headers, timeout=30, proxies=proxies)
            if captcha_response.status_code != 200:
                logger.warning(f"Failed to fetch captcha (status: {captcha_response.status_code})")
                return None
            image = captcha_response.content
            if not use_local:
                break
            answer, confident = captcha_ocr.solve(image)
            if confident or (answer and attempt == fetches):
                logger.info(
                    "Local OCR solved captcha (fetch %d/%d, models agree: %s)",
                    attempt, fetches, confident,
                )
                _save_captcha_for_debug(image)
                return answer

        logger.info("Captcha image downloaded")
        _save_captcha_for_debug(image)

        if not use_auto_solve:
            return None
        if not GPT_API_AVAILABLE:
            logger.warning("GPT API not configured, cannot solve captcha")
            return None
        if use_local:
            logger.info("Local OCR gave no 5-letter answer; falling back to AI")
        captcha_code = solve_captcha_with_ai(image, proxies=proxies)
        if captcha_code:
            return captcha_code
        logger.warning("AI captcha solving failed")
        return None

    except _NETWORK_ERRORS:
        # A dead proxy is a transport failure, not a captcha failure (ADR-063).
        raise
    except Exception as e:
        logger.warning(f"Error processing captcha: {e}")
        return None

# ---------------------------------------------------------------------------
# Core login logic
# ---------------------------------------------------------------------------

def _extract_session_cookie(session, is_curl_cffi):
    """Extract ``_jdb_session`` cookie from session, handling both session types."""
    if is_curl_cffi:
        return session.cookies.get('_jdb_session')
    for cookie in session.cookies:
        if cookie.name == '_jdb_session':
            return cookie.value
    return None


def login_javdb(username, password, proxies=None, cf_cookies=None, user_agent=None, deadline=None):
    """
    Login to JavDB and return session cookie.
    
    Uses RequestHandler's curl_cffi session for browser-like TLS fingerprint
    which helps bypass Cloudflare bot detection. If Cloudflare still blocks
    (Turnstile challenge), attempts a CF bypass service warmup then retries.
    
    Args:
        username: JavDB username/email
        password: JavDB password
        proxies: Optional proxy dict for requests (e.g., {'http': '...', 'https': '...'})
        cf_cookies / user_agent: Cloudflare clearance from ``_fetch_cf_clearance``,
            applied to the session for a retry after a challenged signin POST.
    
    Returns:
        tuple: (success: bool, session_cookie: str, message: str)
    """
    if not username or not password:
        return False, None, "Username or password not configured in config.py"

    # Log proxy usage (masked)
    if proxies:
        masked_proxies = {}
        for k, v in proxies.items():
            if v:
                match = re.match(r'(https?://)([^:]+):([^@]+)@([^:]+):(\d+)', v)
                if match:
                    masked_proxies[k] = f"{match.group(1)}***:***@***:{match.group(5)}"
                else:
                    match2 = re.match(r'(https?://)([^:]+):(\d+)', v)
                    if match2:
                        masked_proxies[k] = f"{match2.group(1)}***:{match2.group(3)}"
                    else:
                        masked_proxies[k] = "***"
        logger.info(f"Using proxy for login: {masked_proxies}")

    # --- Initialise RequestHandler (curl_cffi + CF bypass) ---
    handler = _create_handler()

    is_curl_cffi = handler.use_curl_cffi and handler.curl_cffi_session is not None
    if is_curl_cffi:
        session = handler.curl_cffi_session
        logger.info(f"Using curl_cffi session (impersonate={handler.config.curl_cffi_impersonate}) for Cloudflare bypass")
    else:
        session = requests.Session()
        logger.info("Using standard requests session (curl_cffi not available)")

    headers = handler.BROWSER_HEADERS.copy()
    cookie_domain = '.' + (urlparse(BASE_URL).hostname or 'javdb.com')  # follows mirror BASE_URLs
    for name, value in (cf_cookies or {}).items():
        session.cookies.set(name, value, domain=cookie_domain)
    if user_agent:
        headers['User-Agent'] = user_agent

    try:
        # ==================================================================
        # Step 1: Fetch login page
        # ==================================================================
        logger.info("Step 1: Fetching login page...")
        login_page_url = urljoin(BASE_URL, '/login')

        response = session.get(login_page_url, headers=headers, timeout=30, proxies=proxies)

        # --- Cloudflare challenge handling ---
        if _is_cloudflare_challenge(response):
            logger.warning(f"Cloudflare challenge detected on login page (HTTP {response.status_code})")

            # Attempt 1: CF bypass service warmup
            if _attempt_cf_warmup(handler, login_page_url, proxies):
                from javdb.spider.runtime.sleep import movie_sleep_mgr as _mgr
                logger.info("CF warmup succeeded, retrying login page fetch after cooldown...")
                time.sleep(_mgr.get_cooldown())
                response = session.get(login_page_url, headers=headers, timeout=30, proxies=proxies)

                if _is_cloudflare_challenge(response):
                    logger.warning("Still blocked after warmup, refreshing bypass cache...")
                    handler.refresh_bypass_cache(
                        login_page_url,
                        proxies,
                        force_local=(proxies is None),
                    )
                    time.sleep(_mgr.get_cooldown())
                    response = session.get(login_page_url, headers=headers, timeout=30, proxies=proxies)

                    if _is_cloudflare_challenge(response):
                        return False, None, (
                            f"Blocked by Cloudflare (HTTP {response.status_code}). "
                            "CF bypass warmup and cache refresh both failed."
                        )
            else:
                return False, None, (
                    f"Cloudflare challenge detected (HTTP {response.status_code}). "
                    "CF bypass warmup failed or service unavailable."
                )

        if response.status_code != 200:
            if response.status_code == 403:
                logger.error("HTTP 403 Forbidden - Access denied by JavDB")
                logger.error("This may indicate IP blocking. If using proxy, ensure 'spider' is in PROXY_MODULES config.")
            return False, None, f"Failed to fetch login page (status: {response.status_code})"

        logger.info(f"Login page fetched (status: {response.status_code}, size: {len(response.text)} bytes)")

        # Extract CSRF token
        csrf_token = extract_csrf_token(response.text)
        if csrf_token:
            logger.info(f"CSRF token extracted: {csrf_token[:20]}...")
        else:
            logger.warning("Could not extract CSRF token, proceeding without it...")

        # ==================================================================
        # Step 2: Handle age verification if present
        # ==================================================================
        soup = BeautifulSoup(response.text, 'html.parser')
        age_modal = soup.find('div', class_='modal is-active over18-modal')

        if age_modal:
            logger.info("Step 1.5: Age verification detected, bypassing...")
            age_links = age_modal.find_all('a', href=True)
            for link in age_links:
                if 'over18' in link.get('href', ''):
                    age_url = urljoin(BASE_URL, link.get('href'))
                    age_response = session.get(age_url, headers=headers, timeout=30, proxies=proxies)
                    if age_response.status_code == 200:
                        logger.info("Age verification bypassed")
                        response = session.get(login_page_url, headers=headers, timeout=30, proxies=proxies)
                        csrf_token = extract_csrf_token(response.text)
                    break

        # ==================================================================
        # Step 2.5: Handle captcha
        # ==================================================================
        logger.info("Step 2: Checking for captcha...")
        soup = BeautifulSoup(response.text, 'html.parser')

        captcha_url = find_captcha_url(soup)

        if captcha_url:
            logger.info(f"Captcha detected: {captcha_url}")

            captcha_code = get_captcha_from_user(captcha_url, session, headers, proxies=proxies)
            if not captcha_code:
                return False, None, "Failed to get captcha code from user"
        else:
            logger.info("No captcha detected (or could not find captcha image)")
            captcha_code = None

        # ==================================================================
        # Step 3: Submit login form
        # ==================================================================
        logger.info("Step 3: Submitting login credentials...")
        signin_path = find_signin_action(soup)
        login_url = urljoin(BASE_URL, signin_path)

        login_data = {
            'page': '1',
            'email': username,
            'password': password,
            'remember': '1',
        }

        if captcha_code:
            login_data['_rucaptcha'] = captcha_code

        if csrf_token:
            login_data['authenticity_token'] = csrf_token

        # Mirror the auth panel's fetch(): CSRF in a header, JSON reply.
        post_headers = headers.copy()
        post_headers.update({
            'Content-Type': 'application/x-www-form-urlencoded',
            'Accept': 'application/json',
            'X-CSRF-Token': csrf_token or '',
            'Origin': BASE_URL,
            'Referer': login_page_url,
        })

        logger.info(f"Submitting to: {signin_path}")

        # Captcha solving can eat the lease budget; never POST past it.
        if deadline is not None and time.monotonic() >= deadline:
            message = "Login deadline reached before the signin POST (lease time budget)"
            logger.warning(message)
            return False, None, message

        login_response = session.post(login_url, data=login_data, headers=post_headers,
                                      timeout=30, allow_redirects=True, proxies=proxies)

        # Check for Cloudflare on POST response
        if _is_cloudflare_challenge(login_response):
            # cf-mitigated is only set when Cloudflare itself blocked; an origin 403
            # behind Cloudflare also carries `server: cloudflare` (BFR-051).
            mitigated = getattr(login_response, 'headers', {}).get('cf-mitigated') or 'none'
            return False, None, (
                f"Cloudflare challenge detected during login POST (HTTP {login_response.status_code}, "
                f"cf-mitigated={mitigated}). The session may have expired or IP was flagged."
            )

        logger.info(f"Login request submitted (status: {login_response.status_code})")

        # ==================================================================
        # Check login result (JSON; failures come back as HTTP 422)
        # ==================================================================
        result = parse_signin_response(login_response)
        if result is None:
            if login_response.status_code == 403:
                logger.error("HTTP 403 Forbidden - Access denied by JavDB during login")
                logger.error("This may indicate IP blocking. If using proxy, ensure 'spider' is in PROXY_MODULES config.")
            return False, None, (
                f"Login failed: Unrecognised sign-in response (HTTP {login_response.status_code}) "
                f"from {signin_path}; the JavDB login flow may have changed"
            )
        ok, result_message = result
        if not ok:
            return False, None, result_message
        logger.info("Login successful")

        # ==================================================================
        # Step 4: Extract session cookie
        # ==================================================================
        logger.info("Step 4: Extracting session cookie...")
        session_cookie = _extract_session_cookie(session, is_curl_cffi)

        if not session_cookie:
            return False, None, "Login might have succeeded, but could not extract session cookie"

        logger.info(f"Session cookie extracted: {session_cookie[:10]}***{session_cookie[-10:]}")

        # ==================================================================
        # Step 5: Verify session cookie
        # ==================================================================
        logger.info("Step 5: Verifying session cookie...")
        test_url = urljoin(BASE_URL, '/')
        test_headers = headers.copy()
        test_headers['Cookie'] = f'_jdb_session={session_cookie}'

        test_response = session.get(test_url, headers=test_headers, timeout=30, proxies=proxies)

        if test_response.status_code == 200:
            soup = BeautifulSoup(test_response.text, 'html.parser')
            user_menu = soup.find('a', href='/users/edit') or soup.find('a', href='/logout')
            if user_menu:
                logger.info("Session cookie verified (user logged in)")
            else:
                logger.warning("Could not verify login status, but cookie was extracted")

        return True, session_cookie, "Login successful"

    except _NETWORK_ERRORS as e:
        return False, None, f"Network error: {e}"
    except Exception as e:
        return False, None, f"Unexpected error: {e}"


# ADR-063 D5 — why the last ``login_with_retry`` on this thread failed.  A
# thread-local keeps the 3-tuple return shape unchanged; the caller reads it
# right after the call, in the same thread.
_LAST_FAILURE = threading.local()


def last_login_failure_reason():
    """Reason for the last failed ``login_with_retry`` on this thread, or ``None``."""
    return getattr(_LAST_FAILURE, 'reason', None)


def classify_login_failure(message, *, clearance_used):
    """Map a failed login's message to a reason for proxy blocking (ADR-063 D5).

    ``cf_challenge`` is returned only for a signin POST that Cloudflare still
    challenged after a ``cf_clearance`` retry, because only that shows the
    proxy's IP is flagged.  A challenge on the login page GET is
    ``get_challenge`` (often a broken bypass host), network errors are
    ``transport``, captcha failures ``captcha``, everything else ``other``.
    """
    msg = (message or '').lower()
    if 'cloudflare challenge detected during login post' in msg:
        return 'cf_challenge' if clearance_used and 'cf-mitigated=challenge' in msg else 'other'
    if 'blocked by cloudflare' in msg or 'cloudflare challenge detected' in msg:
        return 'get_challenge'
    if 'network error' in msg:
        return 'transport'
    if any(k in msg for k in ('captcha', '验证码', '驗證碼')):
        return 'captcha'
    return 'other'


def login_with_retry(username, password, max_retries=None, proxies=None, deadline=None):
    """
    Login to JavDB with retry logic for captcha failures.

    This function wraps login_javdb() with retry logic, automatically
    retrying on captcha-related errors.

    Args:
        username: JavDB username/email
        password: JavDB password
        max_retries: Maximum number of retry attempts. Defaults to
            LOGIN_MAX_RETRIES (config key ``LOGIN_MAX_RETRIES``) when None.
            Single-shot captcha accuracy is low (~25%), so several retries
            are expected before a successful solve.
        proxies: Optional proxy dict for requests (e.g., {'http': '...', 'https': '...'})
        deadline: Optional ``time.monotonic()`` value.  No new attempt starts
            once it has passed, so a login stays inside the DO lease it runs
            under (ADR-063 D8).  That failure is classified ``other``.

    Returns:
        tuple: (success: bool, session_cookie: str, message: str)
    """
    if max_retries is None:
        max_retries = LOGIN_MAX_RETRIES
    success = False
    session_cookie = None
    message = None
    clearance = None  # (cookies, user_agent) once fetched after a challenged POST
    cf_cookies = None

    for attempt in range(1, max_retries + 1):
        if deadline is not None and time.monotonic() >= deadline:
            message = "Login deadline reached before the next attempt (lease time budget)"
            logger.warning(message)
            break
        logger.info(f"Login attempt {attempt}/{max_retries}")

        cf_cookies, user_agent = clearance or (None, None)
        extra = {} if deadline is None else {'deadline': deadline}
        success, session_cookie, message = login_javdb(
            username, password, proxies=proxies, cf_cookies=cf_cookies, user_agent=user_agent,
            **extra)

        if success:
            break
        else:
            msg_lower = (message or '').lower()
            is_captcha_error = any(keyword in msg_lower for keyword in [
                'captcha', '验证码', '驗證碼', 'verification'
            ])
            is_cf_error = any(keyword in msg_lower for keyword in [
                'cloudflare', 'cf bypass', 'turnstile'
            ])
            # Fast-fail for proxy-level Cloudflare blocks on login submit:
            # retrying the same proxy immediately is usually futile.
            is_cf_hard_block = (
                is_cf_error
                and 'http 403' in msg_lower
                and (
                    'during login post' in msg_lower
                    or 'during login' in msg_lower
                    or 'access denied by javdb during login' in msg_lower
                )
            )

            if attempt < max_retries:
                from javdb.spider.runtime.sleep import movie_sleep_mgr as _mgr
                if is_captcha_error:
                    logger.warning("Captcha error detected, retrying with new captcha...")
                    time.sleep(_mgr.get_cooldown())
                elif is_cf_hard_block and clearance is None and (
                        clearance := _fetch_cf_clearance(
                            _create_handler(), urljoin(BASE_URL, '/login'), proxies)):
                    # BFR-051: Cloudflare challenges the signin POST from most
                    # proxies; retry once with the bypass service's clearance.
                    logger.warning("Login POST challenged by Cloudflare; retrying with CF clearance cookies")
                    continue
                elif is_cf_hard_block:
                    logger.warning(
                        "Cloudflare hard-block detected on this proxy, "
                        "skipping remaining retries for current login attempt."
                    )
                    logger.warning(f"Error message: {message}")
                    break
                elif is_cf_error:
                    logger.warning("Cloudflare error detected, retrying after cooldown...")
                    logger.warning(f"Error message: {message}")
                    time.sleep(_mgr.get_cooldown())
                    continue
                else:
                    # Generic login failure (not captcha / CF paths above).
                    logger.warning(f"Login failed: {message}")
                    logger.info("Retrying...")
                    time.sleep(_mgr.get_cooldown())
            else:
                logger.error(f"All {max_retries} attempts failed")

    _LAST_FAILURE.reason = None if success else classify_login_failure(
        message, clearance_used=cf_cookies is not None,
    )
    return success, session_cookie, message


def update_config_file(session_cookie):
    """
    Update JAVDB_SESSION_COOKIE in config.py
    
    Args:
        session_cookie: New session cookie value
    
    Returns:
        bool: True if successful, False otherwise
    """
    config_path = 'config.py'

    if not os.path.exists(config_path):
        logger.error(f"{config_path} not found")
        return False

    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            content = f.read()

        pattern = r"(JAVDB_SESSION_COOKIE\s*=\s*['\"])([^'\"]*?)(['\"])"

        if not re.search(pattern, content):
            logger.error("Could not find JAVDB_SESSION_COOKIE in config.py")
            return False

        new_content = re.sub(pattern, rf"\g<1>{session_cookie}\g<3>", content)

        # B.8 (2026-05-12): write atomically via tempfile + os.replace.
        # The previous direct-overwrite path left a window where
        # config.py could be observed as a truncated / half-written
        # file by a peer process (or by a re-read inside the same
        # process if the spider crashed mid-flush), which then crashes
        # at import time with a SyntaxError instead of degrading
        # gracefully against the old cookie.
        atomic_write(config_path, new_content, encoding='utf-8')

        # logger.info(f"Updated {config_path} with new session cookie")
        return True

    except Exception as e:
        logger.error(f"Error updating config.py: {e}")
        return False


def main():
    """Main function"""
    logger.info("=" * 60)
    logger.info("JavDB Auto Login Script (with Captcha + Cloudflare Bypass)")
    logger.info("=" * 60)

    # Check required config. This guard lives here (not at import time) so that
    # importing this module never calls sys.exit().
    if not all([JAVDB_USERNAME, JAVDB_PASSWORD, BASE_URL]):
        logger.error("JAVDB_USERNAME, JAVDB_PASSWORD and BASE_URL must be set in config.py")
        logger.info("To use this script:")
        logger.info("1. Open config.py")
        logger.info("2. Set JAVDB_USERNAME = 'your_email_or_username'")
        logger.info("3. Set JAVDB_PASSWORD = 'your_password'")
        logger.info("4. Run: python3 -m apps.cli.login")
        sys.exit(1)

    # Mask username for privacy
    masked_username = JAVDB_USERNAME[:3] + "***" + JAVDB_USERNAME[-3:] if len(JAVDB_USERNAME) > 6 else JAVDB_USERNAME[:2] + "***"
    logger.info(f"Username: {masked_username}")
    logger.info(f"Base URL: {BASE_URL}")

    # Show captcha solving method
    if GPT_API_AVAILABLE:
        logger.info("Captcha Solving: AI vision (model=%s, max_tokens=%d)",
                    CAPTCHA_MODEL, CAPTCHA_MAX_TOKENS)
    else:
        logger.warning("Captcha Solving: NOT AVAILABLE")
        logger.warning("   - Configure GPT_API_KEY and GPT_API_URL in config.py for AI solving")

    # Show Cloudflare bypass method
    logger.info(f"Cloudflare Bypass: curl_cffi TLS fingerprint + CF bypass service (port {CF_BYPASS_SERVICE_PORT})")
    logger.info(f"CF Bypass Enabled: {CF_BYPASS_ENABLED}")

    # Build proxy config for standalone usage
    proxies, login_proxy_name = _build_proxies_from_config()
    if proxies:
        logger.info(f"Proxy: configured ({len(proxies)} endpoint(s))")
    else:
        logger.info("Proxy: not configured (direct connection)")

    # Perform login with retry logic
    success, session_cookie, message = login_with_retry(
        JAVDB_USERNAME, JAVDB_PASSWORD, max_retries=LOGIN_MAX_RETRIES,
        proxies=proxies,
    )

    logger.info("=" * 60)
    if success:
        logger.info("LOGIN SUCCESSFUL")
        logger.info("=" * 60)
        logger.info(f"Session Cookie: {session_cookie[:10]}***{session_cookie[-10:]}")

        # Update config.py
        logger.info("Updating config.py...")
        if update_config_file(session_cookie):
            logger.info("=" * 60)
            logger.info("ALL DONE!")
            logger.info("=" * 60)
            logger.info("The new session cookie has been saved to config.py")
            logger.info("You can now use the spider with --url parameter:")
            logger.info("  python3 -m apps.cli.spider --url https://javdb.com/actors/...")

            try:
                if os.path.exists('javdb_captcha.png'):
                    os.remove('javdb_captcha.png')
                    logger.info("Cleaned up captcha image file")
            except Exception:
                pass
        else:
            logger.warning("Login successful but failed to update config.py")
            logger.warning(f"Please manually update JAVDB_SESSION_COOKIE in config.py with:")
            logger.warning(f"  {session_cookie[:10]}***{session_cookie[-10:]}")

        # Warm the cross-runner login cache so GitHub Actions runners can adopt
        # this session and skip their own (currently CF-blocked) login. Best
        # effort — independent of the config.py update above and never fatal,
        # so guard even the import against unexpected errors.
        try:
            from javdb.spider.auth.login_state_publish import publish_login_state

            publish_login_state(session_cookie, login_proxy_name)
        except Exception as exc:  # noqa: BLE001 — never fail a successful login
            logger.warning(
                "Skipping login-state publish due to unexpected error: %s", exc,
            )
    else:
        logger.error("LOGIN FAILED")
        logger.info("=" * 60)
        logger.error(f"Error: {message}")
        logger.info("Troubleshooting:")
        logger.info("1. Check your username and password in config.py")
        logger.info("2. Make sure you can login via web browser")
        logger.info("3. AI may have recognized the captcha incorrectly")
        logger.info("4. Check if JavDB changed their login form")
        logger.info("5. Check Cloudflare bypass status - ensure CF bypass service is running")
        logger.info("6. Try with proxy if direct connection is blocked")
        sys.exit(1)


if __name__ == '__main__':
    main()
