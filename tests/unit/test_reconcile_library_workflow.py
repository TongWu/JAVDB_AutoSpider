"""Contracts for the scheduled reconciliation configuration boundary."""

import os
import subprocess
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


def test_reconcile_workflow_repair_failed_live_is_off_by_default_and_wired():
    """The one-off repair must never run on the hourly cron and must be dry by default."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    dispatch = workflow[True]["workflow_dispatch"]["inputs"]["repair_failed_live"]
    assert dispatch["default"] == "off"
    assert dispatch["options"] == ["off", "dry-run", "apply"]

    job = workflow["jobs"]["reconcile"]
    assert job["env"]["INPUT_REPAIR_FAILED_LIVE"] == "${{ inputs.repair_failed_live || 'off' }}"
    script = next(s["run"] for s in job["steps"] if s.get("name", "").startswith("Run all closed-loop"))
    assert '--repair-failed-live --json)' in script


def _run_reconcile_step(tmp_path, *, dry_run: str, repair: str):
    """Run the reconcile step's script against a fake python3 that records its argv."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    script = next(s["run"] for s in workflow["jobs"]["reconcile"]["steps"]
                  if s.get("name", "").startswith("Run all closed-loop"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "python3"
    fake.write_text('#!/bin/sh\necho "$@" > "$ARGV_OUT"\n')
    fake.chmod(0o755)
    argv_out = tmp_path / "argv"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "ARGV_OUT": str(argv_out),
           "INPUT_DRY_RUN": dry_run, "INPUT_REPAIR_FAILED_LIVE": repair,
           "INPUT_STALLED_AFTER_DAYS": "7"}
    proc = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    return proc.returncode, (argv_out.read_text().split() if argv_out.exists() else None)


def test_reconcile_workflow_repair_apply_runs_only_without_dry_run(tmp_path):
    rc, argv = _run_reconcile_step(tmp_path, dry_run="false", repair="apply")
    assert rc == 0
    assert argv == ["-m", "apps.cli.ops.reconcile", "--repair-failed-live", "--json", "--apply"]


def test_reconcile_workflow_repair_apply_with_dry_run_is_rejected(tmp_path):
    rc, argv = _run_reconcile_step(tmp_path, dry_run="true", repair="apply")
    assert rc != 0
    assert argv is None
