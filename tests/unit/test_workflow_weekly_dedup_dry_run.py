from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
WEEKLY_DEDUP = REPO_ROOT / ".github/workflows/WeeklyDedup.yml"
MIGRATION = REPO_ROOT / ".github/workflows/Migration.yml"


def _load_workflow(path: Path) -> dict:
    """Load GitHub workflow scalars without YAML 1.1 coercing ``on``."""
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def _weekly_child_inputs() -> dict[str, str]:
    workflow = _load_workflow(WEEKLY_DEDUP)
    return workflow["jobs"]["align-inventory-history"]["with"]


def _migration_inputs() -> dict[str, dict[str, str]]:
    workflow = _load_workflow(MIGRATION)
    return workflow["on"]["workflow_call"]["inputs"]


def _resolve_weekly_child_inputs(
    *, event_name: str, dry_run: bool, confirm_production: str
) -> dict[str, bool | str]:
    """Evaluate the narrow GitHub expressions used by the reusable call."""
    child = _weekly_child_inputs()

    values: dict[str, bool | str] = {}
    for key, value in child.items():
        if value == "true":
            values[key] = True
        elif value == "false":
            values[key] = False
        elif value == "${{ github.event_name == 'workflow_dispatch' && inputs.dry_run || false }}":
            values[key] = event_name == "workflow_dispatch" and dry_run
        elif value == "${{ github.event_name == 'schedule' && 'I-UNDERSTAND' || inputs.confirm_production }}":
            values[key] = "I-UNDERSTAND" if event_name == "schedule" else confirm_production
        elif value == "${{ github.event_name != 'workflow_dispatch' || inputs.dry_run == false }}":
            values[key] = event_name != "workflow_dispatch" or not dry_run
        else:
            values[key] = value
    return values


def _migration_argv(child_inputs: dict[str, bool | str]) -> list[str]:
    """Run the checked-in migration argv builder with python3 replaced by a printer."""
    migration = _load_workflow(MIGRATION)
    run = next(
        step["run"]
        for step in migration["jobs"]["run-migration"]["steps"]
        if step.get("name") == "Run migration"
    )
    environment = os.environ | {
        "INPUT_DRY_RUN": str(child_inputs["dry_run"]).lower(),
        "INPUT_ALIGN_INVENTORY_HISTORY": str(child_inputs["align_inventory_history"]).lower(),
        "INPUT_ALIGN_SHUFFLE": _migration_inputs()["align_shuffle"]["default"],
        "INPUT_ALIGN_ENQUEUE_QB": str(child_inputs["align_enqueue_qb"]).lower(),
        "INPUT_ALIGN_EXECUTE_DELETE": _migration_inputs()["align_execute_delete"]["default"],
    }
    completed = subprocess.run(
        ["bash", "-c", "python3() { printf '%s\\n' \"$*\"; }\n" + run],
        cwd=REPO_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        check=True,
    )
    return completed.stdout.strip().splitlines()[-1].split()


def _manual_confirmation_exit_code(confirm_production: str) -> int:
    workflow = _load_workflow(WEEKLY_DEDUP)
    run = next(
        step["run"]
        for step in workflow["jobs"]["weekly-dedup"]["steps"]
        if step.get("name") == "Verify production confirmation (manual runs only)"
    )
    completed = subprocess.run(
        ["bash", "-c", run],
        cwd=REPO_ROOT,
        env=os.environ | {"INPUT_CONFIRM_PRODUCTION": confirm_production},
        text=True,
        capture_output=True,
        check=False,
    )
    return completed.returncode


def test_manual_preview_propagates_dry_run_and_overrides_mutating_qb_default():
    defaults = _migration_inputs()
    assert defaults["dry_run"]["default"] == "true"
    assert defaults["align_enqueue_qb"]["default"] == "true"

    child = _resolve_weekly_child_inputs(
        event_name="workflow_dispatch", dry_run=True, confirm_production=""
    )

    assert child["dry_run"] is True
    assert child["confirm_production"] == ""
    assert child["align_enqueue_qb"] is False
    argv = _migration_argv(child)
    assert "--dry-run" in argv
    assert "--align-inventory-history" in argv
    assert "--align-enqueue-qb" not in argv


def test_manual_real_forwards_the_operator_acknowledgement_and_keeps_qb_enqueue():
    child = _resolve_weekly_child_inputs(
        event_name="workflow_dispatch", dry_run=False, confirm_production="I-UNDERSTAND"
    )

    assert child["dry_run"] is False
    assert child["confirm_production"] == "I-UNDERSTAND"
    assert child["align_enqueue_qb"] is True
    argv = _migration_argv(child)
    assert "--dry-run" not in argv
    assert "--align-enqueue-qb" in argv


def test_manual_real_requires_the_existing_explicit_acknowledgement_guard():
    assert _manual_confirmation_exit_code("") == 1
    assert _manual_confirmation_exit_code("I-UNDERSTAND") == 0


def test_scheduled_run_remains_real_and_supplies_its_own_preapproved_acknowledgement():
    child = _resolve_weekly_child_inputs(
        event_name="schedule", dry_run=False, confirm_production=""
    )

    assert child["dry_run"] is False
    assert child["confirm_production"] == "I-UNDERSTAND"
    assert child["align_enqueue_qb"] is True
    argv = _migration_argv(child)
    assert "--dry-run" not in argv
    assert "--align-enqueue-qb" in argv
