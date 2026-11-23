"""BFR-052 #14: the PikPak bridge may now exit 1 on a systemic failure. It
works on torrents from 3+ days ago, so in the ingestion workflows its step
must be continue-on-error: a bridge failure must not skip 'Mark sessions as
committed' and roll back today's spider session."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


@pytest.mark.parametrize("workflow", ["DailyIngestion.yml", "AdHocIngestion.yml"])
def test_pikpak_step_does_not_gate_session_commit(workflow):
    steps = yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"]["run-pipeline"]["steps"]
    pikpak = next(s for s in steps if s.get("id") == "pikpak")

    assert pikpak.get("continue-on-error") is True
