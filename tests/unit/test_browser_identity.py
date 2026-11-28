"""The spider's TLS impersonation and browser headers must describe one browser.

cf_clearance from the bypass service is bound to its User-Agent and fingerprint
(BFR-053 follow-up), so a version or platform mismatch silently voids it.
"""

import re

from javdb.infra.request import RequestConfig, RequestHandler

HEADERS = RequestHandler.BROWSER_HEADERS


def test_impersonate_target_matches_header_versions():
    version = re.fullmatch(r"chrome(\d+)", RequestConfig().curl_cffi_impersonate).group(1)
    assert f"Chrome/{version}.0.0.0" in HEADERS["User-Agent"]
    assert f'"Google Chrome";v="{version}"' in HEADERS["Sec-Ch-Ua"]


def test_platform_header_matches_user_agent():
    assert "Windows NT" in HEADERS["User-Agent"]
    assert HEADERS["Sec-Ch-Ua-Platform"] == '"Windows"'
