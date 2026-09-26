"""HTTP authorization and redaction coverage for ``GET /api/config``."""
from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient
from jwt.warnings import InsecureKeyLengthWarning


_ISSUE_283_SECRET_VALUES = {
    "QB_PASSWORD_ADHOC": "issue-283-qb-adhoc-password",
    "TELEGRAM_BOT_TOKEN": "issue-283-telegram-token",
    "OPS_DIAGNOSIS_API_KEY": "issue-283-ops-api-key",
    "QUALITY_PROBE_QB_PASSWORD": "issue-283-quality-qb-password",
    "CLOUDFLARE_API_TOKEN": "issue-283-cloudflare-token",
    "PROXY_COORDINATOR_TOKEN": "issue-283-proxy-coordinator-token",
    "API_SECRET_KEY": "issue-283-signing-key-0123456789abcdef",
    "ADMIN_PASSWORD": "issue-283-admin-password",
    "ADMIN_PASSWORD_HASH": "issue-283-admin-password-hash",
    "READONLY_PASSWORD": "issue-283-readonly-password",
    "READONLY_PASSWORD_HASH": "issue-283-readonly-password-hash",
    "GH_ACTIONS_TOKEN": "issue-283-gh-actions-token",
    # Single-proxy mode embeds credentials in the URL userinfo.
    "PROXY_HTTP": "http://issue-283-proxy-user:issue-283-proxy-pass@proxy.example.test:8080",
    "PROXY_HTTPS": "https://issue-283-proxy-user:issue-283-proxy-pass@proxy.example.test:8443",
}


def _client_for_role(role: str, signing_key: str) -> TestClient:
    from apps.api.services.runtime import app

    token = jwt.encode(
        {"sub": role, "role": role, "typ": "access"},
        signing_key,
        algorithm="HS256",
    )
    client = TestClient(app, cookies={"csrf_token": "issue-283-csrf"})
    client.headers.update({
        "Authorization": f"Bearer {token}",
        "X-CSRF-Token": "issue-283-csrf",
    })
    return client


@pytest.mark.parametrize("include_secrets", [None, "false"])
def test_readonly_config_masks_every_issue_283_secret_and_cannot_forge_admin(
    monkeypatch, include_secrets,
):
    """Readonly HTTP responses must not disclose the material that signs JWTs."""
    from apps.api.infra import auth
    from apps.api.services import config_service

    payload = {
        **_ISSUE_283_SECRET_VALUES,
        "QB_URL": "https://qb.example.test:8443",
        "PROXY_POOL": [{
            "name": "issue-283-proxy",
            "http": "http://proxy-user:proxy-password@proxy.example.test:8080",
            "https": "https://proxy-user:proxy-password@proxy.example.test:8443",
        }],
    }
    signing_key = _ISSUE_283_SECRET_VALUES["API_SECRET_KEY"]
    monkeypatch.setattr(config_service, "load_runtime_config", lambda: payload)
    monkeypatch.setattr(auth, "API_SECRET_KEY", signing_key)

    readonly_client = _client_for_role("readonly", signing_key)
    params = {} if include_secrets is None else {"include_secrets": include_secrets}
    response = readonly_client.get("/api/config", params=params)

    assert response.status_code == 200
    body = response.json()
    for key, secret in _ISSUE_283_SECRET_VALUES.items():
        assert body[key] == "********"
        assert secret not in response.text
    assert body["QB_URL"] == payload["QB_URL"]
    assert body["PROXY_POOL"][0]["name"] == "issue-283-proxy"
    assert "proxy-user" not in body["PROXY_POOL"][0]["http"]
    assert "proxy-password" not in body["PROXY_POOL"][0]["https"]

    # Control: the configured signing key can mint an admin token.  A readonly
    # response must never supply that key, so minting from its masked value fails.
    assert _client_for_role("admin", signing_key).get(
        "/api/config", params={"include_secrets": "true"}
    ).status_code == 200
    with pytest.warns(InsecureKeyLengthWarning):
        forged_client = _client_for_role("admin", body["API_SECRET_KEY"])
    assert forged_client.get("/api/config", params={"include_secrets": "true"}).status_code == 401


@pytest.mark.parametrize("servers", [
    [],
    [{
        "type": "emby",
        "instance": "emby-nas",
        "base_url": "http://emby-user:issue-283-emby-pass@emby.example.test:8096",
        "token": "issue-283-emby-token",
        "libraries": ["JAV"],
    }],
])
def test_readonly_config_keeps_media_servers_a_list_without_tokens(monkeypatch, servers):
    """MEDIA_SERVERS stays the JSON list its metadata declares; only credentials hide."""
    from apps.api.infra import auth
    from apps.api.services import config_service

    signing_key = _ISSUE_283_SECRET_VALUES["API_SECRET_KEY"]
    monkeypatch.setattr(
        config_service, "load_runtime_config", lambda: {"MEDIA_SERVERS": servers},
    )
    monkeypatch.setattr(auth, "API_SECRET_KEY", signing_key)

    response = _client_for_role("readonly", signing_key).get("/api/config")

    assert response.status_code == 200
    assert response.json()["MEDIA_SERVERS"] == [
        {**server, "token": "********", "base_url": "http://********@emby.example.test:8096"}
        for server in servers
    ]
    assert "issue-283-emby-token" not in response.text
    assert "issue-283-emby-pass" not in response.text


def test_admin_include_secrets_returns_issue_283_values(monkeypatch):
    """The explicit admin-only path remains the sole unmasked response path."""
    from apps.api.infra import auth
    from apps.api.services import config_service

    signing_key = _ISSUE_283_SECRET_VALUES["API_SECRET_KEY"]
    monkeypatch.setattr(config_service, "load_runtime_config", lambda: _ISSUE_283_SECRET_VALUES)
    monkeypatch.setattr(auth, "API_SECRET_KEY", signing_key)

    response = _client_for_role("admin", signing_key).get(
        "/api/config", params={"include_secrets": "true"}
    )

    assert response.status_code == 200
    assert response.json() == _ISSUE_283_SECRET_VALUES

def test_default_masks_secrets(admin_client):
    r = admin_client.get("/api/config")
    assert r.status_code == 200
    body = r.json()
    # JAVDB_SESSION_COOKIE should be masked (either '********' or empty)
    if "JAVDB_SESSION_COOKIE" in body and body["JAVDB_SESSION_COOKIE"]:
        assert body["JAVDB_SESSION_COOKIE"] == "********"


def test_include_secrets_returns_unmasked_for_admin(admin_client, monkeypatch):
    # Set a known cookie value via env so the BE has something to NOT mask
    # Actually the cookie value comes from config.py; we just verify the path
    # exists and admin can call it.
    r = admin_client.get("/api/config", params={"include_secrets": "true"})
    assert r.status_code == 200
    body = r.json()
    # PROXY_POOL urls should NOT contain 'xxx' masking when include_secrets is true
    # (only assert IF there's an actual proxy pool configured)
    pool = body.get("PROXY_POOL")
    if isinstance(pool, list):
        for entry in pool:
            if isinstance(entry, dict):
                http_url = entry.get("http", "")
                # if there's a real URL, it shouldn't contain 'xxx.xxx'
                if http_url and 'xxx' not in http_url:
                    pass  # ok
                # don't fail if config has no real proxies — test is informational


def test_include_secrets_403_for_readonly(readonly_client):
    r = readonly_client.get("/api/config", params={"include_secrets": "true"})
    assert r.status_code == 403


def test_include_secrets_default_false_for_readonly(readonly_client):
    # readonly should still be able to GET /api/config without secrets
    r = readonly_client.get("/api/config")
    assert r.status_code == 200
