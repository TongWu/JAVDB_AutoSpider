"""BFR-052 #28: a manual DailyIngestion dispatch must not displace the queued cron.

GitHub keeps one pending run per concurrency group, so under STORAGE_BACKEND=d1
the group is split by trigger. A manual run may then overlap the cron and must not append to the
cron's Javdb_TodayTitle_<date>.csv.
"""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def test_daily_concurrency_group_is_split_by_trigger_only_for_d1():
    # sqlite / dual commit whole reports/*.db snapshots, so overlapping runs
    # would clobber each other's rows; only d1 may split the group.
    concurrency = _load("DailyIngestion.yml")["concurrency"]
    assert concurrency["group"] == (
        "daily-ingestion-${{ github.ref }}"
        "${{ vars.STORAGE_BACKEND == 'd1' && format('-{0}', github.event_name) || '' }}"
    )
    assert concurrency["cancel-in-progress"] is False


def test_manual_daily_run_writes_its_own_csv():
    steps = _load("DailyIngestion.yml")["jobs"]["run-pipeline"]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "spider")
    assert 'elif [ "$GITHUB_EVENT_NAME" != "schedule" ]; then' in script
    assert '--output-file "Javdb_Manual_$(date -u +%Y%m%d%H%M).csv"' in script


def test_rclone_workflows_keep_shared_group():
    # Two inventory scans must never race on the RcloneInventory swap.
    for name in ("WeeklyDedup.yml", "RcloneManager.yml"):
        assert _load(name)["concurrency"]["group"] == "rclone-manager"
