"""BFR-052 #18: a manual rclone dispatch with default inputs follows vars.RCLONE_FOLDER_PATH.

run_manager_from_options rejects a --root-path that differs from
RCLONE_FOLDER_PATH, so the root_path input must not default to a hard-coded
folder that a deployment's variable may not match.
"""

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
ROOT_EXPR = "${{ inputs.root_path || vars.RCLONE_FOLDER_PATH || 'gdrive:/剧集/不可以色色/JAV-Sync' }}"


@pytest.mark.parametrize("name", ["WeeklyDedup.yml", "RcloneManager.yml"])
def test_root_path_defaults_to_rclone_folder_path(name):
    wf = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert wf[True]["workflow_dispatch"]["inputs"]["root_path"]["default"] == ""
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    assert "INPUT_ROOT_PATH: ${{ inputs.root_path }}" not in text
    assert text.count(f"INPUT_ROOT_PATH: {ROOT_EXPR}") == 2
