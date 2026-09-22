"""Contracts for the scheduled reconciliation configuration boundary."""

import os
from pathlib import Path
from unittest.mock import patch

import yaml

from javdb.infra.config_generator import generate_config_content


WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ReconcileLibrary.yml"


def _config_generation_env() -> dict:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    step = next(
        step
        for step in workflow["jobs"]["reconcile"]["steps"]
        if step["name"] == "Generate config.py from GitHub Variables and Secrets"
    )
    return step["env"]


def test_reconcile_workflow_propagates_tls_policy_to_mixed_qb_config():
    """A self-signed HTTPS primary or adhoc must receive the operator policy.

    The workflow is the production source for this generated configuration;
    omitting the variable forces config generation back to its secure default
    and makes scheduled qB login fail before reconciliation can collect.
    """
    workflow_env = _config_generation_env()
    assert workflow_env["VAR_QB_VERIFY_TLS"] == "${{ vars.QB_VERIFY_TLS }}"

    generated_env = {
        "VAR_QB_URL": "https://primary.example:8080",
        "VAR_QB_URL_ADHOC": "http://adhoc.example:8080",
        "VAR_QB_VERIFY_TLS": "false",
    }
    with patch.dict(os.environ, generated_env, clear=True):
        content = generate_config_content(github_actions_mode=True)

    assert "QB_ALLOW_INSECURE_HTTP = True" in content
    assert "QB_VERIFY_TLS = False" in content


def test_reconcile_workflow_preserves_explicit_insecure_http_policy():
    """The scheduled boundary must not replace an explicit secure-only policy.

    GitHub repository Variables are not inherited by config generation, so
    removing this mapping would silently re-enable HTTP for a mixed endpoint.
    """
    workflow_env = _config_generation_env()
    assert (
        workflow_env["VAR_QB_ALLOW_INSECURE_HTTP"]
        == "${{ vars.QB_ALLOW_INSECURE_HTTP }}"
    )

    generated_env = {
        "VAR_QB_URL": "https://primary.example:8080",
        "VAR_QB_URL_ADHOC": "http://adhoc.example:8080",
        "VAR_QB_ALLOW_INSECURE_HTTP": "false",
    }
    with patch.dict(os.environ, generated_env, clear=True):
        content = generate_config_content(github_actions_mode=True)

    assert "QB_ALLOW_INSECURE_HTTP = False" in content


def test_reconcile_workflow_preserves_configured_request_timeout():
    """Scheduled qB clients must receive an operator's non-default bound."""
    workflow_env = _config_generation_env()
    assert workflow_env["VAR_REQUEST_TIMEOUT"] == "${{ vars.REQUEST_TIMEOUT || '30' }}"

    with patch.dict(os.environ, {"VAR_REQUEST_TIMEOUT": "17"}, clear=True):
        content = generate_config_content(github_actions_mode=True)

    assert "REQUEST_TIMEOUT = 17" in content


def test_generated_qb_config_keeps_tls_verification_enabled_when_unset():
    """The absence of an operator override must preserve the secure default."""
    with patch.dict(os.environ, {"VAR_QB_URL": "https://primary.example:8080"}, clear=True):
        content = generate_config_content(github_actions_mode=True)

    assert "QB_VERIFY_TLS = True" in content
