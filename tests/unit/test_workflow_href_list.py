"""DailyIngestion `href_list` input: parsed into the spider's --href-file TSV."""
import os
import subprocess
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "DailyIngestion.yml"


def _backfill_step_script():
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    for job in wf["jobs"].values():
        for step in job.get("steps", []):
            if step.get("id") == "backfill":
                return step["run"]
    raise AssertionError("backfill step not found")


def _run(tmp_path, href_list):
    env = dict(
        os.environ,
        RUNNER_TEMP=str(tmp_path),
        GITHUB_OUTPUT=str(tmp_path / "out.txt"),
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary.md"),
        INPUT_HREF_LIST=href_list,
        INPUT_BACKFILL_AFTER_ID="",
    )
    return subprocess.run(["bash", "-c", _backfill_step_script()], env=env,
                          capture_output=True, text=True)


def test_pairs_become_tsv_and_recovery_label(tmp_path):
    res = _run(tmp_path, "/v/abc12 ABC-123;/v/xyz9 XYZ-001\n/v/q1 Q-1\n")
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "backfill-hrefs.tsv").read_text() == (
        "/v/abc12\tABC-123\n/v/xyz9\tXYZ-001\n/v/q1\tQ-1\n")
    out = (tmp_path / "out.txt").read_text()
    assert "label=Recovery" in out and "href_file=" in out


def test_malformed_entry_fails_without_writing(tmp_path):
    res = _run(tmp_path, "/v/abc12 ABC-123;rm -rf / x")
    assert res.returncode != 0
    assert "invalid href_list entries" in res.stderr
    assert not (tmp_path / "backfill-hrefs.tsv").exists()


def test_full_urls_accepted_and_non_detail_paths_rejected(tmp_path):
    ok = _run(tmp_path, "https://javdb.com/v/abc12 ABC-123")
    assert ok.returncode == 0, ok.stderr
    bad = _run(tmp_path, "/other/v/abc12 ABC-123")
    assert bad.returncode != 0 and "invalid href_list entries" in bad.stderr


def test_empty_list_fails(tmp_path):
    res = _run(tmp_path, " ; \n ")
    assert res.returncode != 0
    assert not (tmp_path / "backfill-hrefs.tsv").exists()
