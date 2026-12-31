"""Regression tests for two workflow setup steps:

1. ``resolve_write_mode`` — selects ``JAVDB_HISTORY_WRITE_MODE`` for the
   run. Per ADR-006 this step no longer reads ``.publish-config.yml`` —
   the audit fallback is replaced by a hard pause. The remaining
   precedence is: ``workflow_dispatch`` override → default ``pending``.

2. ``pause_gate`` (new in ADR-006) — reads ``pipeline_paused_until``
   from ``.publish-config.yml``. If the timestamp is in the future the
   step records ``paused=true`` so every downstream job gates on
   ``needs.setup.outputs.paused != 'true'`` and skips. This is the
   replacement for the legacy ``pending_mode_disabled_until`` flag.

The pause-gate test specifically guards against the 2026-05
``IndentationError`` regression: YAML's literal-block indent stripping
silently broke the previous ``python3 -c "<multi-line>"`` form. The
heredoc ``python3 - <<'PY'`` is the fix and must not be reverted.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = (
    REPO_ROOT / ".github" / "workflows" / "DailyIngestion.yml",
    REPO_ROOT / ".github" / "workflows" / "AdHocIngestion.yml",
)
D1_STAGING_WORKFLOWS = WORKFLOWS + (
    REPO_ROOT / ".github" / "workflows" / "Migration.yml",
    REPO_ROOT / ".github" / "workflows" / "RcloneManager.yml",
    REPO_ROOT / ".github" / "workflows" / "WeeklyDedup.yml",
)
TEST_INGESTION = REPO_ROOT / ".github" / "workflows" / "TestIngestion.yml"
QB_FILE_FILTER = REPO_ROOT / ".github" / "workflows" / "QBFileFilter.yml"
SUBSCRIPTION_MONITOR = REPO_ROOT / ".github" / "workflows" / "SubscriptionMonitor.yml"
ADR010_D1_GATE_WORKFLOWS = D1_STAGING_WORKFLOWS + (
    TEST_INGESTION,
    QB_FILE_FILTER,
    REPO_ROOT / ".github" / "workflows" / "RollbackD1.yml",
    REPO_ROOT / ".github" / "workflows" / "StaleSessionCleanup.yml",
)
ADR010_D1_GATE_ENV = {
    "D1_RECOVERY_OUTBOX_ENABLED": "${{ vars.D1_RECOVERY_OUTBOX_ENABLED || 'false' }}",
    "D1_BATCHING_ENABLED": "${{ vars.D1_BATCHING_ENABLED || 'false' }}",
    "D1_STARTUP_REPLAY_ENABLED": "${{ vars.D1_STARTUP_REPLAY_ENABLED || 'false' }}",
}
TORRENT_QUALITY_CONFIG_ENV = {
    "VAR_TORRENT_QUALITY_EVIDENCE_ENABLED": "${{ vars.TORRENT_QUALITY_EVIDENCE_ENABLED || 'false' }}",
    "VAR_TORRENT_QUALITY_POLICY_MODE": "${{ vars.TORRENT_QUALITY_POLICY_MODE || 'shadow' }}",
    "VAR_TORRENT_QUALITY_CATEGORIES": "${{ vars.TORRENT_QUALITY_CATEGORIES || '' }}",
}
WORKFLOW_DISPATCH_INPUT_LIMIT = 25
ALL_WORKFLOW_FILES = tuple(
    sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
)


def _extract_run(workflow_path: Path, step_id: str) -> str:
    """Return the parsed ``run:`` body of the named step."""
    with workflow_path.open() as f:
        data = yaml.safe_load(f)
    for job in data["jobs"].values():
        for step in job.get("steps", []):
            if step.get("id") == step_id:
                return step["run"]
    raise AssertionError(
        f"step id={step_id!r} not found in {workflow_path.name}"
    )


def _extract_step(workflow_path: Path, step_id: str) -> dict:
    """Return the parsed workflow step with the named id."""
    with workflow_path.open() as f:
        data = yaml.safe_load(f)
    for job in data["jobs"].values():
        for step in job.get("steps", []):
            if step.get("id") == step_id:
                return step
    raise AssertionError(
        f"step id={step_id!r} not found in {workflow_path.name}"
    )


def _workflow_text(workflow_path: Path) -> str:
    return workflow_path.read_text(encoding="utf-8")


def _load_workflow(workflow_path: Path) -> dict:
    with workflow_path.open() as f:
        return yaml.safe_load(f)


def _workflow_on(data: dict) -> dict:
    # PyYAML follows YAML 1.1 and parses the GitHub Actions key `on` as True.
    return data.get("on") or data.get(True) or {}


@pytest.mark.parametrize(
    ("scheduled", "apply", "scope", "expect_apply"),
    [
        ("true", "false", "all", True),
        ("false", "true", "all", True),
        ("false", "true", "operations", True),
        ("false", "true", "history", False),
        ("false", "true", "reports", False),
        ("false", "false", "all", False),
    ],
)
def test_stale_cleanup_snapshot_retention_apply_honours_operations_scope(
    tmp_path, scheduled, apply, scope, expect_apply,
):
    """Manual history/reports cleanup must not delete Operations-D1 snapshots."""
    workflow = REPO_ROOT / ".github" / "workflows" / "StaleSessionCleanup.yml"
    step = next(
        step for job in _load_workflow(workflow)["jobs"].values()
        for step in job.get("steps", [])
        if step.get("name") == "Retain configuration snapshots for 90 days"
    )
    run = step["run"]
    assert "SNAPSHOT_APPLY=false" in run
    assert '[ "$INPUT_IS_SCHEDULED" = "true" ]' in run
    assert '[ "$INPUT_APPLY" = "true" ]' in run
    assert '[ "$INPUT_SCOPE" = "all" ]' in run
    assert '[ "$INPUT_SCOPE" = "operations" ]' in run
    assert 'if [ "$SNAPSHOT_APPLY" = "true" ]; then' in run

    fake_python = tmp_path / "python3"
    fake_python.write_text(
        "#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> \"$SNAPSHOT_ARGS\"\n",
        encoding="utf-8",
    )
    fake_python.chmod(0o755)
    args_path = tmp_path / "snapshot_args"
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "SNAPSHOT_ARGS": str(args_path),
        "INPUT_IS_SCHEDULED": scheduled,
        "INPUT_APPLY": apply,
        "INPUT_SCOPE": scope,
    }
    completed = subprocess.run(["bash", "-e", "-c", run], env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    command = args_path.read_text(encoding="utf-8").strip()
    assert command == (
        "-m apps.cli.db.cleanup_config_snapshots --apply"
        if expect_apply else "-m apps.cli.db.cleanup_config_snapshots"
    )


def _inject_override(run_script: str, value: str) -> str:
    return run_script.replace("${{ inputs.write_mode_override }}", value)


def _run(script: str, cwd: Path) -> tuple[str, str, int, dict[str, str]]:
    """Run *script* under bash in *cwd* and capture stdout/stderr/rc/outputs."""
    gh_output = cwd / "gh_output"
    gh_output.write_text("")
    env = os.environ.copy()
    env["GITHUB_OUTPUT"] = str(gh_output)
    proc = subprocess.run(
        ["bash", "-c", script],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
    )
    outputs: dict[str, str] = {}
    for line in gh_output.read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            outputs[k] = v
    return proc.stdout, proc.stderr, proc.returncode, outputs


def _write_fake_python_for_daily_spider(bin_dir: Path) -> Path:
    fake_python = bin_dir / "python3"
    fake_python.write_text(
        """#!/usr/bin/env bash
set -u

if [ "${1:-}" = "-m" ] && [ "${2:-}" = "apps.cli.spider" ]; then
  result_json=""
  while [ "$#" -gt 0 ]; do
    if [ "$1" = "--result-json" ]; then
      shift
      result_json="$1"
    fi
    shift || true
  done

  echo "fake spider streamed log"
  if [ "${FAKE_WRITE_RESULT_JSON:-true}" = "true" ]; then
    cat > "$result_json" <<'JSON'
{"csv_path":"reports/DailyReport/failure.csv","session_id":"20260526T005000.000000Z-0001-0001","dedup_csv_path":"reports/dedup.csv","stats":{"pages":"1-2","found":3,"parsed":2,"skipped":1,"failed":0,"no_new":0}}
JSON
  fi
  exit "${FAKE_SPIDER_EXIT:-0}"
fi

if [ "${1:-}" = "-m" ] && [ "${2:-}" = "apps.cli.ops.run_result_outputs" ]; then
  result_json=""
  github_output=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --result-json)
        shift
        result_json="$1"
        ;;
      --github-output)
        shift
        github_output="$1"
        ;;
    esac
    shift || true
  done

  echo "helper invoked" >> "$RUNNER_TEMP/helper-invoked"
  if [ "${FAKE_HELPER_EXIT:-0}" != "0" ]; then
    echo "fake helper failed" >&2
    exit "$FAKE_HELPER_EXIT"
  fi
  if [ ! -s "$result_json" ]; then
    echo "fake helper missing result JSON" >&2
    exit 24
  fi

  outputs='csv_filename=reports/DailyReport/failure.csv
session_id=20260526T005000.000000Z-0001-0001
dedup_csv_path=reports/dedup.csv
stat_pages=1-2
stat_found=3
stat_parsed=2
stat_skipped=1
stat_failed=0
stat_no_new=0'
  printf '%s\n' "$outputs" >> "$github_output"
  printf '%s\n' "$outputs"
  exit 0
fi

echo "unexpected fake python invocation: $*" >&2
exit 99
""",
        encoding="utf-8",
    )
    fake_python.chmod(0o755)
    return fake_python


def _write_fake_python_for_adhoc_spider(bin_dir: Path) -> Path:
    fake_python = bin_dir / "python3"
    fake_python.write_text(
        """#!/usr/bin/env bash
set -u

if [ "${1:-}" = "-m" ] && [ "${2:-}" = "apps.cli.spider" ]; then
  result_json=""
  while [ "$#" -gt 0 ]; do
    if [ "$1" = "--result-json" ]; then
      shift
      result_json="$1"
    fi
    shift || true
  done

  echo "fake adhoc spider streamed log"
  if [ "${FAKE_WRITE_RESULT_JSON:-true}" = "true" ]; then
    cat > "$result_json" <<'JSON'
{"csv_path":"reports/AdHoc/failure.csv","session_id":"20260526T005000.000000Z-0001-0001","dedup_csv_path":"reports/dedup.csv","stats":{"pages":"1-2","found":3,"parsed":2,"skipped":1,"failed":0,"no_new":0}}
JSON
  fi
  exit "${FAKE_SPIDER_EXIT:-0}"
fi

if [ "${1:-}" = "-m" ] && [ "${2:-}" = "apps.cli.ops.run_result_outputs" ]; then
  result_json=""
  github_output=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --result-json)
        shift
        result_json="$1"
        ;;
      --github-output)
        shift
        github_output="$1"
        ;;
    esac
    shift || true
  done

  echo "helper invoked" >> "$RUNNER_TEMP/helper-invoked"
  if [ "${FAKE_HELPER_EXIT:-0}" != "0" ]; then
    echo "fake helper failed" >&2
    exit "$FAKE_HELPER_EXIT"
  fi
  if [ ! -s "$result_json" ]; then
    echo "fake helper missing result JSON" >&2
    exit 24
  fi

  outputs='csv_filename=reports/AdHoc/failure.csv
session_id=20260526T005000.000000Z-0001-0001
dedup_csv_path=reports/dedup.csv
stat_pages=1-2
stat_found=3
stat_parsed=2
stat_skipped=1
stat_failed=0
stat_no_new=0'
  printf '%s\n' "$outputs" >> "$github_output"
  printf '%s\n' "$outputs"
  exit 0
fi

echo "unexpected fake python invocation: $*" >&2
exit 99
""",
        encoding="utf-8",
    )
    fake_python.chmod(0o755)
    return fake_python


def _write_fake_python_for_test_ingestion_spider(
    bin_dir: Path,
    csv_path: str,
) -> Path:
    fake_python = bin_dir / "python3"
    fake_python.write_text(
        f"""#!/usr/bin/env bash
set -u

if [ "${{1:-}}" = "-m" ] && [ "${{2:-}}" = "apps.cli.spider" ]; then
  result_json=""
  while [ "$#" -gt 0 ]; do
    if [ "$1" = "--result-json" ]; then
      shift
      result_json="$1"
    fi
    shift || true
  done

  echo "fake TestIngestion spider streamed log"
  if [ "${{FAKE_WRITE_RESULT_JSON:-true}}" = "true" ]; then
    cat > "$result_json" <<'JSON'
{{"csv_path":"{csv_path}","session_id":"20260526T005000.000000Z-0001-0001","stats":{{"pages":"1-2","found":3,"parsed":2,"skipped":1,"failed":0,"no_new":0}}}}
JSON
  fi
  exit "${{FAKE_SPIDER_EXIT:-0}}"
fi

if [ "${{1:-}}" = "-m" ] && [ "${{2:-}}" = "apps.cli.ops.run_result_outputs" ]; then
  result_json=""
  github_output=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --result-json)
        shift
        result_json="$1"
        ;;
      --github-output)
        shift
        github_output="$1"
        ;;
    esac
    shift || true
  done

  echo "helper invoked" >> "$RUNNER_TEMP/helper-invoked"
  if [ "${{FAKE_HELPER_EXIT:-0}}" != "0" ]; then
    echo "fake helper failed" >&2
    exit "$FAKE_HELPER_EXIT"
  fi
  if [ ! -s "$result_json" ]; then
    echo "fake helper missing result JSON" >&2
    exit 24
  fi

  outputs='csv_filename={csv_path}
session_id=20260526T005000.000000Z-0001-0001
stat_pages=1-2
stat_found=3
stat_parsed=2
stat_skipped=1
stat_failed=0
stat_no_new=0'
  printf '%s\n' "$outputs" >> "$github_output"
  printf '%s\n' "$outputs"
  exit 0
fi

echo "unexpected fake python invocation: $*" >&2
exit 99
""",
        encoding="utf-8",
    )
    fake_python.chmod(0o755)
    return fake_python


def _run_daily_spider_step(
    script: str,
    tmp_path: Path,
    *,
    spider_exit: int,
    helper_exit: int = 0,
    write_result_json: bool = True,
    stale_result_json: bool = False,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    bin_dir = tmp_path / "bin"
    runner_temp = tmp_path / "runner_temp"
    bin_dir.mkdir()
    runner_temp.mkdir()
    if stale_result_json:
        (runner_temp / "spider-result.json").write_text(
            '{"csv_path":"stale.csv"}',
            encoding="utf-8",
        )
    _write_fake_python_for_daily_spider(bin_dir)

    gh_output = tmp_path / "gh_output"
    gh_output.write_text("")
    gh_summary = tmp_path / "step_summary.md"
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "GITHUB_OUTPUT": str(gh_output),
            "GITHUB_STEP_SUMMARY": str(gh_summary),
            "RUNNER_TEMP": str(runner_temp),
            "INPUT_DISABLE_ALL_FILTERS": "false",
            "INPUT_ENABLE_RCLONE_FILTER": "true",
            "INPUT_ENABLE_DEDUP": "false",
            "INPUT_ENABLE_REDOWNLOAD": "false",
            "INPUT_REDOWNLOAD_THRESHOLD": "0.30",
            "INPUT_ALWAYS_BYPASS_TIME": "",
            "SCHEDULE_ENABLE_DEDUP": "false",
            "SCHEDULE_ENABLE_REDOWNLOAD": "false",
            "FAKE_SPIDER_EXIT": str(spider_exit),
            "FAKE_HELPER_EXIT": str(helper_exit),
            "FAKE_WRITE_RESULT_JSON": "true" if write_result_json else "false",
        }
    )
    proc = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    return proc, gh_output, gh_summary


def _run_test_ingestion_spider_step(
    script: str,
    tmp_path: Path,
    *,
    csv_path: str,
    spider_exit: int,
    helper_exit: int = 0,
    write_result_json: bool = True,
    stale_result_json: bool = False,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    bin_dir = tmp_path / "bin"
    runner_temp = tmp_path / "runner_temp"
    bin_dir.mkdir()
    runner_temp.mkdir()
    if stale_result_json:
        for name in ("daily-spider-result.json", "adhoc-spider-result.json"):
            (runner_temp / name).write_text(
                '{"csv_path":"stale.csv"}',
                encoding="utf-8",
            )
    _write_fake_python_for_test_ingestion_spider(bin_dir, csv_path)

    gh_output = tmp_path / "gh_output"
    gh_output.write_text("")
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "GITHUB_OUTPUT": str(gh_output),
            "RUNNER_TEMP": str(runner_temp),
            "FAKE_SPIDER_EXIT": str(spider_exit),
            "FAKE_HELPER_EXIT": str(helper_exit),
            "FAKE_WRITE_RESULT_JSON": "true" if write_result_json else "false",
        }
    )
    proc = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    return proc, gh_output


def _run_adhoc_spider_step(
    script: str,
    tmp_path: Path,
    *,
    spider_exit: int,
    helper_exit: int = 0,
    write_result_json: bool = True,
    stale_result_json: bool = False,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    bin_dir = tmp_path / "bin"
    runner_temp = tmp_path / "runner_temp"
    bin_dir.mkdir()
    runner_temp.mkdir()
    if stale_result_json:
        (runner_temp / "spider-result.json").write_text(
            '{"csv_path":"stale.csv"}',
            encoding="utf-8",
        )
    _write_fake_python_for_adhoc_spider(bin_dir)

    gh_output = tmp_path / "gh_output"
    gh_output.write_text("")
    gh_summary = tmp_path / "step_summary.md"
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "GITHUB_OUTPUT": str(gh_output),
            "GITHUB_STEP_SUMMARY": str(gh_summary),
            "RUNNER_TEMP": str(runner_temp),
            "INPUT_URL": "https://javdb.com/actors/test",
            "INPUT_START_PAGE": "1",
            "INPUT_END_PAGE": "",
            "INPUT_PHASE": "all",
            "INPUT_DISABLE_ALL_FILTERS": "false",
            "INPUT_HISTORY_FILTER": "false",
            "INPUT_DATE_FILTER": "false",
            "INPUT_ENABLE_RCLONE_FILTER": "false",
            "INPUT_PROXY_SPIDER": "true",
            "INPUT_ALWAYS_BYPASS_TIME": "",
            "INPUT_ENABLE_DEDUP": "true",
            "INPUT_ENABLE_REDOWNLOAD": "false",
            "INPUT_REDOWNLOAD_THRESHOLD": "0.30",
            "FAKE_SPIDER_EXIT": str(spider_exit),
            "FAKE_HELPER_EXIT": str(helper_exit),
            "FAKE_WRITE_RESULT_JSON": "true" if write_result_json else "false",
        }
    )
    proc = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    return proc, gh_output, gh_summary


def _future_iso(hours: int = 1) -> str:
    return (
        dt.datetime.now(tz=dt.timezone.utc) + dt.timedelta(hours=hours)
    ).isoformat()


def _past_iso(hours: int = 1) -> str:
    return (
        dt.datetime.now(tz=dt.timezone.utc) - dt.timedelta(hours=hours)
    ).isoformat()


@pytest.mark.parametrize("workflow", ALL_WORKFLOW_FILES, ids=lambda p: p.name)
def test_workflow_dispatch_inputs_stay_under_github_limit(workflow):
    data = _load_workflow(workflow)
    workflow_dispatch = _workflow_on(data).get("workflow_dispatch")
    if not isinstance(workflow_dispatch, dict):
        return

    inputs = workflow_dispatch.get("inputs") or {}
    assert len(inputs) <= WORKFLOW_DISPATCH_INPUT_LIMIT, (
        f"{workflow.name} defines {len(inputs)} workflow_dispatch inputs; "
        f"GitHub Actions allows at most {WORKFLOW_DISPATCH_INPUT_LIMIT}"
    )


def test_subscription_monitor_preserves_manual_proxy_false():
    """Manual proxy_spider=false must not fall back to the scheduled default."""
    data = _load_workflow(SUBSCRIPTION_MONITOR)
    env = data["jobs"]["monitor"]["env"]

    expected = "${{ github.event_name == 'workflow_dispatch' && (inputs.proxy_spider && 'true' || 'false') || 'true' }}"
    assert env["INPUT_PROXY_SPIDER"] == expected


# ──────────────────────────────────────────────────────────────────────
# resolve_write_mode: trivial after ADR-006 — workflow_dispatch override
# or default 'pending'. .publish-config.yml is no longer consulted here.
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_resolve_write_mode_honours_override(workflow, tmp_path):
    base = _extract_run(workflow, "resolve_write_mode")
    script = _inject_override(base, "pending")
    _, stderr, rc, outputs = _run(script, tmp_path)
    assert rc == 0, f"script exited {rc}; stderr={stderr!r}"
    assert outputs.get("mode") == "pending"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_resolve_write_mode_defaults_to_pending(workflow, tmp_path):
    """Empty override → mode=pending. Even if a .publish-config.yml with
    the legacy ``pending_mode_disabled_until`` exists, this step no
    longer reads it (the pause gate handles pauses now)."""
    base = _extract_run(workflow, "resolve_write_mode")
    # Drop a legacy marker to prove resolve_write_mode ignores it.
    (tmp_path / ".publish-config.yml").write_text(
        f"pending_mode_disabled_until: '{_future_iso()}'\n"
    )
    script = _inject_override(base, "")
    _, stderr, rc, outputs = _run(script, tmp_path)
    assert rc == 0, f"script exited {rc}; stderr={stderr!r}"
    assert outputs.get("mode") == "pending", (
        "resolve_write_mode must not consult .publish-config.yml after ADR-006"
    )


# ──────────────────────────────────────────────────────────────────────
# pause_gate: the new ADR-006 step. Reads pipeline_paused_until from
# .publish-config.yml and emits paused=true|false.
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_pause_gate_handles_all_branches(workflow, tmp_path):
    """Every state of .publish-config.yml maps to the documented paused value."""
    base = _extract_run(workflow, "pause_gate")

    future_iso = _future_iso()
    past_iso = _past_iso()
    case_configs: dict[str, str | None] = {
        "no_config_file":           None,
        "config_no_marker":         "exclude_paths: []\n",
        "future_marker_unquoted":   f"pipeline_paused_until: {future_iso}\n",
        "future_marker_quoted":     f"pipeline_paused_until: '{future_iso}'\n",
        "past_marker_quoted":       f"pipeline_paused_until: '{past_iso}'\n",
        "invalid_marker":           "pipeline_paused_until: 'not-a-date'\n",
        "legacy_marker_ignored":    f"pending_mode_disabled_until: '{future_iso}'\n",
    }
    case_expected = {
        "no_config_file":         "false",
        "config_no_marker":       "false",
        "future_marker_unquoted": "true",
        "future_marker_quoted":   "true",
        "past_marker_quoted":     "false",
        "invalid_marker":         "false",
        # ADR-006 explicitly switched from pending_mode_disabled_until to
        # pipeline_paused_until — the legacy key must be silently ignored
        # so a stale .publish-config.yml entry can't pause the pipeline
        # forever post-rollout.
        "legacy_marker_ignored":  "false",
    }

    failures = []
    for label, config_yaml in case_configs.items():
        case_dir = tmp_path / label
        case_dir.mkdir()
        if config_yaml is not None:
            (case_dir / ".publish-config.yml").write_text(config_yaml)
        stdout, stderr, rc, outputs = _run(base, case_dir)
        expected = case_expected[label]
        if rc != 0 or outputs.get("paused") != expected:
            failures.append(
                f"{label}: rc={rc} paused={outputs.get('paused')!r} "
                f"expected={expected!r}\n"
                f"  stdout={stdout!r}\n  stderr={stderr!r}"
            )
    assert not failures, (
        f"pause_gate regressed in {workflow.name}:\n"
        + "\n".join(failures)
    )


def test_pause_gate_no_indentation_error(tmp_path):
    """Pause-gate inherits the heredoc form from the retired
    ``resolve_write_mode`` reader; if a future refactor reverts to
    inline ``python3 -c "..."``, YAML's literal-block indent stripping
    will silently turn this into an ``IndentationError`` and the gate
    will permanently miss future pauses. Lock in the heredoc form."""
    base = _extract_run(WORKFLOWS[0], "pause_gate")
    case_dir = tmp_path / "indent_check"
    case_dir.mkdir()
    (case_dir / ".publish-config.yml").write_text(
        f"pipeline_paused_until: '{_future_iso()}'\n"
    )
    _, stderr, rc, outputs = _run(base, case_dir)
    assert "IndentationError" not in stderr, (
        f"Python heredoc regression: {stderr}"
    )
    assert rc == 0, f"script exited {rc}; stderr={stderr!r}"
    assert outputs.get("paused") == "true", (
        f"future marker not honoured (paused={outputs.get('paused')!r}); "
        "pause gate broken"
    )


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_pause_gate_uses_heredoc_form(workflow):
    """The pause gate must use ``python3 - <<'PY'`` (heredoc) or invoke
    a separate script. Inline ``python3 -c`` with a multi-line literal
    is the 2026-05 regression mode and is banned."""
    body = _extract_run(workflow, "pause_gate")
    if "python3 -c" in body and "<<" not in body:
        pytest.fail(
            f"{workflow.name}: pause_gate uses inline `python3 -c` — "
            f"this re-introduces the YAML literal-block indent bug "
            f"(see ADR-006 §D3 history). Use `python3 - <<'PY'` heredoc."
        )


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_d1_state_artifacts_are_archived_for_ingestion_workflows(workflow):
    text = _workflow_text(workflow)

    for filename in (
        "d1_drift.jsonl",
        "d1_drift.processed.jsonl",
        "d1_recovery_outbox.jsonl",
        "d1_recovery_outbox.processed.jsonl",
        "d1_port_summary.json",
    ):
        assert f"$REPORTS_DIR/D1/{filename}" in text
    assert 'FILES_TO_ARCHIVE="$FILES_TO_ARCHIVE $D1_STATE_FILE"' in text


def test_daily_reports_artifact_skips_rebuildable_d1_outputs():
    text = _workflow_text(WORKFLOWS[0])

    assert 'if [ "$STORAGE_BACKEND" != "d1" ]; then' in text
    assert '"$REPORTS_DIR/parsed_movies_history.csv"' in text
    assert '"$REPORTS_DIR/history.db"' in text
    assert 'DEDUP_CSV_PATH: ${{ steps.spider.outputs.dedup_csv_path }}' in text
    assert 'if [ -n "$DEDUP_CSV_PATH" ] && [ -f "$DEDUP_CSV_PATH" ]; then' in text
    assert 'find "$REPORTS_DIR/Dedup" -name "*.csv" -type f' not in text


@pytest.mark.parametrize("exported", [True, False])
@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_reports_artifact_ships_dedup_history_exported_by_this_run(workflow, exported, tmp_path):
    """The email job checks out the repo afresh, so tonight's export only reaches it via the artifact."""
    steps = yaml.safe_load(_workflow_text(workflow))["jobs"]["run-pipeline"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "Encrypt and upload reports artifact")
    script = script.replace("${{ steps.spider.outputs.csv_filename }}", "")

    history = tmp_path / "reports" / "dedup_history.csv"
    history.parent.mkdir()
    history.write_text("last week\n")
    (history.parent / "rclone_inventory.csv").write_text("inventory\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "base"]):
        subprocess.run([*git, *args], cwd=tmp_path, check=True)
    if exported:
        history.write_text("tonight\n")

    env = {**os.environ, "ARTIFACT_KEY": "k", "REPORTS_DIR": "reports", "STORAGE_BACKEND": "d1", "DEDUP_CSV_PATH": ""}
    subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, check=True)
    names = subprocess.run(
        ["bash", "-c", "openssl enc -aes-256-cbc -d -pbkdf2 -iter 100000 "
         "-in encrypted_artifacts/reports.tar.gz.enc -pass pass:k | tar -tzf -"],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    ).stdout.split()

    assert "reports/rclone_inventory.csv" in names
    # An unchanged checkout copy must stay out: commit-results would lay it
    # over a newer export that another workflow pushed meanwhile.
    assert ("reports/dedup_history.csv" in names) is exported


@pytest.mark.parametrize("workflow", D1_STAGING_WORKFLOWS, ids=lambda p: p.name)
def test_d1_state_files_are_staged_for_private_workflows(workflow):
    text = _workflow_text(workflow)

    for filename in (
        "d1_drift.jsonl",
        "d1_drift.processed.jsonl",
        "d1_recovery_outbox.jsonl",
        "d1_recovery_outbox.processed.jsonl",
        "d1_port_summary.json",
    ):
        assert f"$REPORTS_DIR/D1/{filename}" in text
    assert 'git add "$D1_STATE_FILE" 2>/dev/null || true' in text


@pytest.mark.parametrize(
    "workflow",
    ADR010_D1_GATE_WORKFLOWS,
    ids=lambda p: p.name,
)
def test_d1_gate_environment_vars_are_exported_for_d1_workflow_jobs(workflow):
    """D1 feature gates are GitHub Environment variables, so workflow jobs
    must export them into the runner environment before Python can read them."""
    jobs = _load_workflow(workflow)["jobs"]

    missing: list[str] = []
    for job_name, job in jobs.items():
        if job.get("environment") != "Production":
            continue
        job_env = job.get("env", {})
        for env_name, expected_expr in ADR010_D1_GATE_ENV.items():
            if job_env.get(env_name) != expected_expr:
                missing.append(f"{job_name}.{env_name}")

    assert not missing, (
        f"{workflow.name} does not export ADR-010 D1 gates: "
        + ", ".join(missing)
    )


def test_qb_file_filter_collects_torrent_quality_evidence_in_shadow_mode():
    data = _load_workflow(QB_FILE_FILTER)

    setup_steps = data["jobs"]["setup"]["steps"]
    config_step = next(
        step
        for step in setup_steps
        if step.get("name") == "Generate config.py from GitHub Variables and Secrets"
    )
    for env_name, expected_expr in TORRENT_QUALITY_CONFIG_ENV.items():
        assert config_step["env"].get(env_name) == expected_expr

    run_steps = data["jobs"]["run-file-filter"]["steps"]
    step_names = [step.get("name") for step in run_steps]
    filter_index = step_names.index("Run qBittorrent File Filter")
    collector_index = step_names.index(
        "Collect torrent quality evidence (ADR-024, shadow)"
    )

    assert collector_index == filter_index + 1
    collector_step = run_steps[collector_index]
    condition = collector_step.get("if", "")
    assert "vars.TORRENT_QUALITY_EVIDENCE_ENABLED == 'true'" in condition
    assert "github.event.inputs.dry_run != 'true'" in condition

    assert collector_step["env"].get("QB_EVIDENCE_CATEGORIES") == (
        "${{ github.event.inputs.categories || "
        "vars.TORRENT_QUALITY_CATEGORIES || "
        """'["Ad Hoc", "Daily Ingestion", "顶级"]' }}"""
    )
    assert "QB_FILTER_CATEGORIES" not in collector_step["env"]

    run_script = collector_step.get("run", "")
    assert "apps.cli.qb.quality_evidence" in run_script
    assert 'ARGS=(--days "$DAYS")' in run_script
    assert 'ARGS+=(--categories "$QB_EVIDENCE_CATEGORIES")' in run_script
    assert '"${ARGS[@]}"' in run_script
    assert "eval" not in run_script


def test_public_publish_refuses_recovery_payloads():
    workflow = REPO_ROOT / ".github" / "workflows" / "publish-to-public.yml"
    if not workflow.exists():
        pytest.skip(
            "publish-to-public.yml is private-only "
            "(.publish-config.yml exclude_paths); absent on the public mirror"
        )
    text = _workflow_text(workflow)

    assert "d1_recovery_outbox.jsonl" in text
    assert "d1_recovery_outbox.processed.jsonl" in text
    assert "refusing public publish" in text


def test_bash_available_for_runs():
    """Skip the harness with a clear message when bash is missing."""
    if shutil.which("bash") is None:
        pytest.skip("bash not on PATH; cannot run workflow run scripts")


def test_daily_spider_consumes_result_json_not_stdout_markers():
    step = _extract_step(WORKFLOWS[0], "spider")
    body = step["run"]

    assert 'SPIDER_RESULT_JSON="$RUNNER_TEMP/spider-result.json"' in body
    assert 'rm -f "$SPIDER_RESULT_JSON"' in body
    assert 'SPIDER_CMD+=(--result-json "$SPIDER_RESULT_JSON")' in body
    assert '"${SPIDER_CMD[@]}" 2>&1 | tee "$RUNNER_TEMP/spider.log"' in body
    assert "SPIDER_EXIT=${PIPESTATUS[0]}" in body
    assert "python3 -m apps.cli.ops.run_result_outputs" in body
    assert "--result-json \"$SPIDER_RESULT_JSON\"" in body
    assert "--github-output \"$GITHUB_OUTPUT\"" in body
    assert "RESULT_HELPER_EXIT=${PIPESTATUS[0]}" in body
    assert "grep \"^SPIDER_" not in body
    assert "grep '^SPIDER_" not in body
    assert "SPIDER_OUTPUT=" not in body


def test_daily_spider_failure_still_runs_result_helper_under_errexit(tmp_path):
    body = _extract_step(WORKFLOWS[0], "spider")["run"]

    proc, gh_output, gh_summary = _run_daily_spider_step(
        body,
        tmp_path,
        spider_exit=7,
    )

    assert proc.returncode == 7
    assert "Spider exited with code 7" in proc.stdout
    assert (tmp_path / "runner_temp" / "helper-invoked").exists()
    assert "csv_filename=reports/DailyReport/failure.csv" in gh_output.read_text()
    summary = gh_summary.read_text()
    assert "| pages | 1-2 |" in summary
    assert "| csv | `reports/DailyReport/failure.csv` |" in summary


def test_daily_spider_clears_stale_result_json_before_run(tmp_path):
    body = _extract_step(WORKFLOWS[0], "spider")["run"]

    proc, _, _ = _run_daily_spider_step(
        body,
        tmp_path,
        spider_exit=7,
        write_result_json=False,
        stale_result_json=True,
    )

    assert proc.returncode == 7
    assert "fake helper missing result JSON" in proc.stderr
    assert "stale.csv" not in (tmp_path / "gh_output").read_text()


def test_daily_spider_helper_failure_is_captured_under_errexit(tmp_path):
    body = _extract_step(WORKFLOWS[0], "spider")["run"]

    proc, _, _ = _run_daily_spider_step(
        body,
        tmp_path,
        spider_exit=0,
        helper_exit=23,
    )

    assert proc.returncode == 23
    assert "Result output helper exited with code 23" in proc.stdout


def test_adhoc_spider_consumes_result_json_not_stdout_markers():
    step = _extract_step(WORKFLOWS[1], "spider")
    body = step["run"]

    assert 'SPIDER_RESULT_JSON="$RUNNER_TEMP/spider-result.json"' in body
    assert 'rm -f "$SPIDER_RESULT_JSON"' in body
    assert 'SPIDER_CMD+=(--result-json "$SPIDER_RESULT_JSON")' in body
    assert '"${SPIDER_CMD[@]}" 2>&1 | tee "$RUNNER_TEMP/spider.log"' in body
    assert "SPIDER_EXIT=${PIPESTATUS[0]}" in body
    assert "python3 -m apps.cli.ops.run_result_outputs" in body
    assert "--result-json \"$SPIDER_RESULT_JSON\"" in body
    assert "--github-output \"$GITHUB_OUTPUT\"" in body
    assert "RESULT_HELPER_EXIT=${PIPESTATUS[0]}" in body
    assert "## Spider run summary (Ad-Hoc)" in body
    assert "grep \"^SPIDER_" not in body
    assert "grep '^SPIDER_" not in body
    assert "SPIDER_OUTPUT=" not in body


def test_adhoc_spider_clears_stale_result_json_before_run(tmp_path):
    body = _extract_step(WORKFLOWS[1], "spider")["run"]

    proc, _, _ = _run_adhoc_spider_step(
        body,
        tmp_path,
        spider_exit=7,
        write_result_json=False,
        stale_result_json=True,
    )

    assert proc.returncode == 7
    assert "fake helper missing result JSON" in proc.stderr
    assert "stale.csv" not in (tmp_path / "gh_output").read_text()


@pytest.mark.parametrize(
    ("step_id", "result_json"),
    (
        ("daily_spider", "daily-spider-result.json"),
        ("adhoc_spider", "adhoc-spider-result.json"),
    ),
)
def test_test_ingestion_spider_consumes_result_json_not_stdout_markers(
    step_id,
    result_json,
):
    body = _extract_step(TEST_INGESTION, step_id)["run"]

    assert f'SPIDER_RESULT_JSON="$RUNNER_TEMP/{result_json}"' in body
    assert 'rm -f "$SPIDER_RESULT_JSON"' in body
    assert "--result-json \"$SPIDER_RESULT_JSON\"" in body
    assert "| tee /dev/stderr" in body
    assert "SPIDER_EXIT=${PIPESTATUS[0]}" in body
    assert "python3 -m apps.cli.ops.run_result_outputs" in body
    assert "--github-output \"$GITHUB_OUTPUT\"" in body
    assert "RESULT_HELPER_EXIT=${PIPESTATUS[0]}" in body
    assert "grep \"^SPIDER_" not in body
    assert "grep '^SPIDER_" not in body
    assert "SPIDER_OUTPUT=" not in body


@pytest.mark.parametrize(
    ("step_id", "csv_path"),
    (
        ("daily_spider", "reports/DailyReport/failure.csv"),
        ("adhoc_spider", "reports/AdHoc/failure.csv"),
    ),
)
def test_test_ingestion_spider_failure_takes_precedence_over_helper_failure(
    step_id,
    csv_path,
    tmp_path,
):
    body = _extract_step(TEST_INGESTION, step_id)["run"]

    proc, _ = _run_test_ingestion_spider_step(
        body,
        tmp_path,
        csv_path=csv_path,
        spider_exit=7,
        write_result_json=False,
    )

    assert proc.returncode == 7
    assert "fake helper missing result JSON" in proc.stderr
    assert "Spider exited with code 7" in proc.stdout
    assert (tmp_path / "runner_temp" / "helper-invoked").exists()


@pytest.mark.parametrize(
    ("step_id", "csv_path"),
    [
        ("daily_spider", "reports/DailyReport/failure.csv"),
        ("adhoc_spider", "reports/AdHoc/failure.csv"),
    ],
)
def test_test_ingestion_spider_clears_stale_result_json_before_run(
    step_id,
    csv_path,
    tmp_path,
):
    body = _extract_step(TEST_INGESTION, step_id)["run"]

    proc, gh_output = _run_test_ingestion_spider_step(
        body,
        tmp_path,
        csv_path=csv_path,
        spider_exit=7,
        write_result_json=False,
        stale_result_json=True,
    )

    assert proc.returncode == 7
    assert "fake helper missing result JSON" in proc.stderr
    assert "stale.csv" not in gh_output.read_text()


@pytest.mark.parametrize(
    ("step_id", "csv_path"),
    (
        ("daily_spider", "reports/DailyReport/failure.csv"),
        ("adhoc_spider", "reports/AdHoc/failure.csv"),
    ),
)
def test_test_ingestion_helper_failure_is_captured_when_spider_succeeds(
    step_id,
    csv_path,
    tmp_path,
):
    body = _extract_step(TEST_INGESTION, step_id)["run"]

    proc, _ = _run_test_ingestion_spider_step(
        body,
        tmp_path,
        csv_path=csv_path,
        spider_exit=0,
        helper_exit=23,
    )

    assert proc.returncode == 23
    assert "Result output helper exited with code 23" in proc.stdout
    assert (tmp_path / "runner_temp" / "helper-invoked").exists()


def test_adhoc_spider_failure_still_runs_result_helper_under_errexit(tmp_path):
    body = _extract_step(WORKFLOWS[1], "spider")["run"]

    proc, gh_output, gh_summary = _run_adhoc_spider_step(
        body,
        tmp_path,
        spider_exit=7,
    )

    assert proc.returncode == 7
    assert "Spider exited with code 7" in proc.stdout
    assert (tmp_path / "runner_temp" / "helper-invoked").exists()
    assert "csv_filename=reports/AdHoc/failure.csv" in gh_output.read_text()
    summary = gh_summary.read_text()
    assert "## Spider run summary (Ad-Hoc)" in summary
    assert "| pages | 1-2 |" in summary
    assert "| csv | `reports/AdHoc/failure.csv` |" in summary


def test_daily_ingestion_runs_ops_diagnosis_before_email():
    text = _workflow_text(WORKFLOWS[0])
    assert "Diagnose failed run (ADR-026)" in text
    assert "python3 -m apps.cli.ops.diagnose_run" in text
    assert "--workflow-name DailyIngestion" in text
    assert "OPS_DIAGNOSIS_JSON" in text
    assert "steps.status.outputs.has_failure == 'true'" in text
    assert text.index("Diagnose failed run (ADR-026)") < text.index("OPS_DIAGNOSIS_JSON")
    assert "python3 -m json.tool \"$DIAG_JSON\"" in text


def test_adhoc_ingestion_runs_ops_diagnosis_before_email():
    text = _workflow_text(WORKFLOWS[1])
    assert "Diagnose failed run (ADR-026)" in text
    assert "python3 -m apps.cli.ops.diagnose_run" in text
    assert "--workflow-name AdHocIngestion" in text
    assert "OPS_DIAGNOSIS_JSON" in text
    assert "steps.status.outputs.has_failure == 'true'" in text
    assert text.index("Diagnose failed run (ADR-026)") < text.index("OPS_DIAGNOSIS_JSON")
    assert "python3 -m json.tool \"$DIAG_JSON\"" in text


def test_test_ingestion_smokes_ops_diagnosis_without_d1():
    text = _workflow_text(TEST_INGESTION)
    assert "Smoke test ops diagnosis CLI (ADR-026)" in text
    assert "python3 -m apps.cli.ops.diagnose_run" in text
    assert "--workflow-name TestIngestion" in text
    assert "STORAGE_BACKEND: sqlite" in text
    assert "if [ $EXIT_CODE -gt 1 ]" in text
    assert "python3 -m json.tool reports/ops/test_ops_diagnosis.json" in text
