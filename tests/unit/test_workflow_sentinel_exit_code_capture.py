"""Regression tests for the Site Contract Sentinel canary exit-code policy.

The workflow step is executed with GitHub's implicit ``bash -e`` plus the
step's explicit ``pipefail``.  The fake ``python3`` is deliberately inert:
it only returns the requested sentinel CLI code and never contacts a service.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "SiteContractSentinel.yml"


def _workflow_on(document: dict) -> dict:
    """Handle PyYAML 1.1 parsing GitHub Actions' ``on`` as ``True``."""
    return document.get("on") or document.get(True) or {}


def _canary_run() -> str:
    with WORKFLOW.open(encoding="utf-8") as workflow_file:
        document = yaml.safe_load(workflow_file)
    for step in document["jobs"]["canary"]["steps"]:
        if step.get("id") == "canary":
            return step["run"]
    raise AssertionError("Site Contract Sentinel canary step was not found")


def _write_inert_python(bin_dir: Path) -> None:
    fake_python = bin_dir / "python3"
    fake_python.write_text(
        """#!/usr/bin/env bash
if [ "${1:-}" = "-m" ] && [ "${2:-}" = "apps.cli.ops.sentinel" ]; then
  printf '{"inert":true,"exit_code":%s}\\n' "${SENTINEL_STUB_EXIT:?}"
  exit "$SENTINEL_STUB_EXIT"
fi
printf 'unexpected fake python invocation: %s\\n' "$*" >&2
exit 99
""",
        encoding="utf-8",
    )
    fake_python.chmod(0o755)


def _write_failing_tee(bin_dir: Path) -> None:
    fake_tee = bin_dir / "tee"
    fake_tee.write_text(
        """#!/usr/bin/env bash
cat >/dev/null
printf 'inert tee failure\\n' >&2
exit "${TEE_STUB_EXIT:?}"
""",
        encoding="utf-8",
    )
    fake_tee.chmod(0o755)


def _run_canary_step(
    tmp_path: Path, sentinel_exit: int, *, tee_exit: int = 0
) -> tuple[subprocess.CompletedProcess[str], Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_inert_python(bin_dir)
    if tee_exit:
        _write_failing_tee(bin_dir)
    github_output = tmp_path / "github_output"
    github_output.write_text("", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "GITHUB_OUTPUT": str(github_output),
            "GITHUB_RUN_ID": "inert-run",
            "GITHUB_RUN_ATTEMPT": "1",
            "SENTINEL_STUB_EXIT": str(sentinel_exit),
            "TEE_STUB_EXIT": str(tee_exit),
        }
    )
    return (
        subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", _canary_run()],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        ),
        github_output,
    )


@pytest.mark.parametrize(
    ("sentinel_exit", "expected_step_exit"),
    ((0, 0), (4, 0), (3, 3), (1, 1), (7, 7)),
)
def test_canary_captures_and_classifies_exit_codes_under_github_shell(
    tmp_path: Path, sentinel_exit: int, expected_step_exit: int
) -> None:
    """All completed CLI calls expose their code before workflow policy runs."""
    process, github_output = _run_canary_step(tmp_path, sentinel_exit)

    assert process.returncode == expected_step_exit
    assert github_output.read_text(encoding="utf-8") == f"exit_code={sentinel_exit}\n"


@pytest.mark.parametrize("sentinel_exit", (0, 4))
def test_canary_fails_when_tee_cannot_write_an_accepted_sentinel_log(
    tmp_path: Path, sentinel_exit: int
) -> None:
    """Log persistence failure must override otherwise accepted sentinel codes."""
    process, github_output = _run_canary_step(
        tmp_path, sentinel_exit, tee_exit=17
    )

    assert process.returncode == 17
    assert github_output.read_text(encoding="utf-8") == f"exit_code={sentinel_exit}\n"
    assert "Canary log write failed (tee exited with code 17)" in process.stderr


def test_sentinel_remains_manual_only_and_preserves_incident_invocation() -> None:
    """The repair must not alter scheduling or the canary's incident contract."""
    with WORKFLOW.open(encoding="utf-8") as workflow_file:
        document = yaml.safe_load(workflow_file)
    workflow_on = _workflow_on(document)
    run = _canary_run()

    assert set(workflow_on) == {"workflow_dispatch"}
    assert "--canary --json --run-id \"$GITHUB_RUN_ID\" --attempt \"$GITHUB_RUN_ATTEMPT\"" in run
