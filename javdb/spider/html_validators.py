"""HTML validators and generic helpers used by the spider runtime.

Provides Rust-accelerated detectors with pure-Python fallbacks for:
- ``is_login_page`` — login page detection
- ``is_maintenance_page`` — maintenance / service-unavailable detection
- ``validate_index_html`` — index page structural validation
- ``result_to_dict`` — generic dataclass-or-method-to-dict coercion

These helpers were previously housed in ``javdb.spider.parser`` /
``javdb.spider._parser_support``. They were relocated as part of
ADR-011 Phase 3 so that the parser adapter can be deleted.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Tuple

from bs4 import BeautifulSoup

from javdb.infra.logging import get_logger


logger = get_logger(__name__)


try:
    from javdb.rust_core import is_login_page as _rust_is_login_page
    from javdb.rust_core import validate_index_html as _rust_validate_index_html

    RUST_PARSER_EXTRAS_AVAILABLE = True
except ImportError:
    RUST_PARSER_EXTRAS_AVAILABLE = False
    _rust_is_login_page = None
    _rust_validate_index_html = None


_LOGIN_REQUIRED_TEXT_MARKERS = (
    "due to copyright restrictions",
    "not available in your country",
)

_MAINTENANCE_MARKERS = (
    "系統維護中",
    "系统维护中",
    "system maintenance",
    "service unavailable",
    "temporarily unavailable",
    "暫時無法使用",
)

# Cloudflare interstitials. ``challenge-platform`` was tried as a marker but
# reverted: Cloudflare injects that script path into every response on a zone
# with bot management enabled, challenge or not, so it false-positived on
# genuine successful fetches (verified 2026-08-07 against a live CF-Bypass
# response — real javdb.com content, movie-list and all, that still 404'd
# through this check because the beacon script was present). The two
# remaining markers are copy that only appears on an actual interstitial:
# "Just a moment..." = managed challenge / IUAM, "Security Verification" =
# the older Turnstile page javdb served until 2026-08.
_CF_CHALLENGE_MARKERS = (
    "just a moment...",
    "security verification",
)


def _has_login_required_text(html: str) -> bool:
    lower_html = html.lower()
    return all(marker in lower_html for marker in _LOGIN_REQUIRED_TEXT_MARKERS)


def is_maintenance_page(html: str) -> bool:
    """Detect javdb maintenance or service-unavailable pages."""
    if not html:
        return False
    lower_html = html.lower()
    if any(marker.lower() in lower_html for marker in _MAINTENANCE_MARKERS):
        return True
    if len(html) < 2000 and "<html" in lower_html:
        if "movie-list" not in lower_html and "video-detail" not in lower_html:
            if "503" in html or "502" in html or "maintenance" in lower_html:
                return True
    return False


def is_cf_challenge_page(html: str) -> bool:
    """Detect a Cloudflare challenge interstitial of any kind.

    Covers the managed-challenge / "Just a moment..." page javdb switched to
    in 2026-08 as well as the older Turnstile "Security Verification" page.
    A challenge is a *site-wide* condition — every egress IP sees it — so
    callers must not charge it to the proxy that happened to fetch it.

    Note this is deliberately NOT a Cloudflare *block* (error 1020,
    "Sorry, you have been blocked"): a block IS IP-specific and should keep
    counting against the proxy.
    """
    if not html:
        return False
    lowered = html.lower()
    return any(marker in lowered for marker in _CF_CHALLENGE_MARKERS)


def is_cf_block_page(html: str) -> bool:
    """Detect a Cloudflare block (error 1020), which targets this egress IP."""
    return bool(html) and "sorry, you have been blocked" in html.lower()


def is_missing_page(html: str) -> bool:
    """Detect JavDB's 404 page, which the bypass service returns with HTTP 200."""
    if not html:
        return False
    title = html.partition("<title>")[2].partition("</title>")[0]
    return "頁面未找到" in title and "404" in title


def result_to_dict(result: Any) -> dict:
    if hasattr(result, "to_dict"):
        return result.to_dict()
    return asdict(result)


def is_login_page(html: str) -> bool:
    if not html:
        return False
    if _has_login_required_text(html):
        return True
    if RUST_PARSER_EXTRAS_AVAILABLE:
        try:
            return bool(_rust_is_login_page(html))
        except Exception as exc:
            logger.debug(
                "Rust login-page detection failed; falling back to Python parser: %s",
                exc,
                exc_info=True,
            )
    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.find("title")
    if title_tag:
        title_text = title_tag.get_text().strip().lower()
        if "登入" in title_text or "login" in title_text:
            return True
    return False


def validate_index_html(html: str) -> Tuple[bool, bool]:
    if RUST_PARSER_EXTRAS_AVAILABLE:
        try:
            return _rust_validate_index_html(html)
        except Exception as exc:
            logger.debug(
                "Rust index HTML validation failed; falling back to Python parser: %s",
                exc,
                exc_info=True,
            )
    soup = BeautifulSoup(html, "html.parser")
    movie_list = soup.find("div", class_=lambda x: x and "movie-list" in x)
    if movie_list:
        movie_items = movie_list.find_all("div", class_="item")
        if len(movie_items) > 0:
            return True, False
        return False, True

    page_text = soup.get_text()
    empty_message_div = soup.find("div", class_="empty-message")
    age_modal = soup.select_one("div.modal.is-active.over18-modal")
    has_no_content_msg = (
        "No content yet" in page_text
        or "No result" in page_text
        or "暫無內容" in page_text
        or "暂无内容" in page_text
        or empty_message_div is not None
    )
    # No size heuristic: a large page without these markers is unreadable,
    # not the end of the listing (BFR-052).
    if empty_message_div is not None or (not age_modal and has_no_content_msg):
        return False, True
    return False, False
