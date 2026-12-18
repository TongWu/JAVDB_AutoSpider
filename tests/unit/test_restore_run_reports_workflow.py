"""Behaviour of RestoreRunReports.yml's "Stage restored reports" step.

The step script is run verbatim in a scratch git repo. A report is restored
only if the branch has not changed it since the source run's commit; that
boundary must hold through shallow checkouts, merges and fast-forwards.
SQLite mirrors and D1 replay/reconciliation logs are never staged.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/RestoreRunReports.yml"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git required")


def _stage_script() -> str:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["restore"]["steps"]
    return next(s for s in steps if s["name"] == "Stage restored reports")["run"]


def _git(repo: Path, *args: str, date: str | None = None) -> str:
    env = dict(os.environ)
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _init(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")


def _commit(repo: Path, msg: str, date: str) -> str:
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", msg, date=date)
    return _git(repo, "rev-parse", "HEAD")


def _stage(repo: Path, restore: Path, run_head_sha: str) -> subprocess.CompletedProcess:
    env = dict(
        os.environ,
        RESTORE_DIR=str(restore),
        RUN_ID="1",
        RUN_HEAD_SHA=run_head_sha,
        REPORTS_DIR="reports",
        DAILY_REPORT_DIR="reports/DailyReport",
        AD_HOC_DIR="reports/AdHoc",
    )
    return subprocess.run(
        ["bash", "-c", _stage_script()], cwd=repo, env=env, capture_output=True, text=True
    )


def _staged(repo: Path) -> set[str]:
    return set(_git(repo, "diff", "--cached", "--name-only").split())


def test_restores_untouched_and_new_files_skips_newer_in_shallow_checkout(tmp_path):
    origin, restore = tmp_path / "origin", tmp_path / "restore"
    _init(origin)
    _write(origin / "reports/pikpak_bridge_history.csv", "old\n")
    _write(origin / "reports/D1/d1_port_summary.json", "{}\n")
    run_sha = _commit(origin, "before run", "2026-12-17T12:00:00Z")
    _write(origin / "reports/D1/d1_port_summary.json", '{"newer": 1}\n')
    _commit(origin, "later run updates summary", "2026-12-18T13:00:00Z")
    # Unrelated tip commit: in a depth-1 checkout (the actions/checkout
    # default) git would blame every file on it.
    _write(origin / "README.md", "x\n")
    _commit(origin, "unrelated", "2026-12-18T14:00:00Z")

    repo = tmp_path / "repo"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", f"file://{origin}", str(repo)], check=True
    )
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")

    _write(restore / "reports/pikpak_bridge_history.csv", "old\nrun\n")
    _write(restore / "reports/D1/d1_port_summary.json", '{"run": 1}\n')
    _write(restore / "reports/DailyReport/2026/12/Javdb_TodayTitle_20261218.csv", "a,b\n")
    _write(restore / "reports/history.db", "sqlite")
    _write(restore / "reports/D1/d1_drift.jsonl", "{}\n")

    result = _stage(repo, restore, run_sha)
    assert result.returncode == 0, result.stderr
    assert _staged(repo) == {
        "reports/pikpak_bridge_history.csv",
        "reports/DailyReport/2026/12/Javdb_TodayTitle_20261218.csv",
    }
    assert "Skipping reports/D1/d1_port_summary.json" in result.stdout
    assert (repo / "reports/D1/d1_port_summary.json").read_text() == '{"newer": 1}\n'


@pytest.mark.parametrize("merge_args", [["--no-ff", "-m", "merge side"], ["--ff-only"]])
def test_skips_report_changed_on_side_branch_before_run_but_landed_after(tmp_path, merge_args):
    """The side commit predates the run, so a time-based check would miss it
    whether it lands by merge commit or by fast-forward."""
    repo, restore = tmp_path / "repo", tmp_path / "restore"
    _init(repo)
    _write(repo / "reports/dedup_history.csv", "base\n")
    run_sha = _commit(repo, "base", "2026-12-17T10:00:00Z")
    _git(repo, "checkout", "-qb", "side")
    _write(repo / "reports/dedup_history.csv", "side\n")
    _commit(repo, "side edit", "2026-12-17T11:00:00Z")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", *merge_args, "side", date="2026-12-18T13:00:00Z")

    _write(restore / "reports/dedup_history.csv", "run snapshot\n")
    result = _stage(repo, restore, run_sha)
    assert result.returncode == 0, result.stderr
    assert _staged(repo) == set()
    assert (repo / "reports/dedup_history.csv").read_text() == "side\n"


def test_skips_report_whose_run_content_was_dropped_by_reverse_ours_merge(tmp_path):
    """The run's commit reaches HEAD only as a second parent of a `-s ours`
    merge, so the first-parent log is empty yet the file differs."""
    repo, restore = tmp_path / "repo", tmp_path / "restore"
    _init(repo)
    _write(repo / "reports/dedup_history.csv", "pre\n")
    _commit(repo, "base", "2026-12-17T09:00:00Z")
    _git(repo, "branch", "side")
    _write(repo / "reports/dedup_history.csv", "run commit\n")
    run_sha = _commit(repo, "run commit", "2026-12-17T10:00:00Z")
    _git(repo, "checkout", "-q", "side")
    _write(repo / "README.md", "x\n")
    _commit(repo, "side unrelated", "2026-12-17T11:00:00Z")
    _git(repo, "merge", "-q", "-s", "ours", "-m", "ours", "main", date="2026-12-18T13:00:00Z")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--ff-only", "side")

    _write(restore / "reports/dedup_history.csv", "run snapshot\n")
    result = _stage(repo, restore, run_sha)
    assert result.returncode == 0, result.stderr
    assert _staged(repo) == set()
    assert (repo / "reports/dedup_history.csv").read_text() == "pre\n"


def test_refuses_when_run_commit_is_not_on_the_branch(tmp_path):
    repo, restore = tmp_path / "repo", tmp_path / "restore"
    _init(repo)
    _write(repo / "README.md", "x\n")
    _commit(repo, "base", "2026-12-17T10:00:00Z")
    _git(repo, "checkout", "-qb", "other")
    _write(repo / "other.txt", "y\n")
    other_sha = _commit(repo, "other", "2026-12-17T11:00:00Z")
    _git(repo, "checkout", "-q", "main")

    _write(restore / "reports/DailyReport/x.csv", "a\n")
    result = _stage(repo, restore, other_sha)
    assert result.returncode != 0
    assert "not on this branch's history" in result.stdout
    assert _staged(repo) == set()
