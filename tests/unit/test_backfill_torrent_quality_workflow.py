"""The BackfillTorrentQuality batch loop: dry by default, resumes, stops on count=0 or a failure."""

import os
import subprocess
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/BackfillTorrentQuality.yml"

# Fake backfill CLI: logs its argv, then reports count/next_after_id by --after-id
# (0 -> 2 movies, next 7; 7 -> 0 movies), or exits 1 when FAIL_AT matches.
FAKE = r'''#!/bin/bash
echo "$@" >> "$ARGV_LOG"
while [ $# -gt 0 ]; do
  case "$1" in --after-id) after="$2"; shift;; --github-output) out="$2"; shift;; esac; shift
done
if [ "$after" = "$FAIL_AT" ]; then echo "write_failed_ids=3,5"; printf 'count=2\nnext_after_id=9\n' >> "$out"; exit 1; fi
[ -n "$FETCH_FAIL" ] && echo "fetch_failed_ids=$FETCH_FAIL"
if [ "$after" = "0" ]; then printf 'count=2\nnext_after_id=7\n' >> "$out"; else printf 'count=0\nnext_after_id=%s\n' "$after" >> "$out"; fi
'''


def _run(tmp_path, *, dry_run="true", fail_at="", max_batches="10", fetch_fail=""):
    script = next(s["run"] for s in yaml.safe_load(WORKFLOW.read_text())["jobs"]["backfill"]["steps"]
                  if s.get("name") == "Run backfill batches")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "python3").write_text(FAKE)
    (bin_dir / "python3").chmod(0o755)
    log, summary = tmp_path / "argv", tmp_path / "summary"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "ARGV_LOG": str(log),
           "FAIL_AT": fail_at, "FETCH_FAIL": fetch_fail, "GITHUB_STEP_SUMMARY": str(summary), "INPUT_DRY_RUN": dry_run,
           "INPUT_AFTER_ID": "0", "INPUT_LIMIT": "500", "INPUT_MAX_BATCHES": max_batches,
           "INPUT_SINCE": "", "INPUT_NO_PROXY": "false"}
    # The shell GitHub Actions uses for `run:` steps: bash --noprofile --norc -eo pipefail.
    (tmp_path / "step.sh").write_text(script)
    proc = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(tmp_path / "step.sh")],
                          cwd=tmp_path, env=env, capture_output=True, text=True)
    return proc.returncode, log.read_text().splitlines(), summary.read_text()


def test_dispatch_defaults_to_dry_run_and_guards_apply():
    wf = yaml.safe_load(WORKFLOW.read_text())
    assert wf[True]["workflow_dispatch"]["inputs"]["dry_run"]["default"] is True
    guard = next(s for s in wf["jobs"]["backfill"]["steps"] if s["name"] == "Verify production confirmation")
    assert guard["if"] == "${{ inputs.dry_run == false }}" and "I-UNDERSTAND" in guard["run"]
    # A dry run must not replay the D1 outbox (that writes production D1).
    assert wf["jobs"]["backfill"]["env"]["D1_STARTUP_REPLAY_ENABLED"] == (
        "${{ (inputs.dry_run == false && vars.D1_STARTUP_REPLAY_ENABLED) || 'false' }}")


def test_loop_feeds_next_after_id_and_stops_at_count_zero(tmp_path):
    rc, argv, summary = _run(tmp_path)
    assert rc == 0
    assert [a.split()[a.split().index("--after-id") + 1] for a in argv] == ["0", "7"]
    assert all("--apply" not in a for a in argv)
    assert "after_id=7" in summary


def test_apply_only_when_not_dry_run(tmp_path):
    _, argv, _ = _run(tmp_path, dry_run="false")
    assert all("--apply" in a for a in argv)


def test_failed_batch_stops_the_loop_and_fails_the_job(tmp_path):
    rc, argv, summary = _run(tmp_path, fail_at="0")
    assert rc == 1 and len(argv) == 1
    assert "after_id=9" in summary
    # The cursor moved past the failed movies: the summary must list them to re-run first.
    assert "--movie-ids 3,5 --apply" in summary
    assert "--recompute-hires --movie-ids 3,5 --apply" in summary


def test_max_batches_bounds_the_loop(tmp_path):
    _, argv, _ = _run(tmp_path, max_batches="1")
    assert len(argv) == 1


def test_fetch_failed_rerun_command_matches_the_mode(tmp_path):
    _, _, applied = _run(tmp_path / "a", dry_run="false", fetch_fail="7")
    _, _, previewed = _run(tmp_path / "p", dry_run="true", fetch_fail="7")
    # Both batches report id 7, hence "7,7".
    assert "`--movie-ids 7,7 --apply`" in applied
    assert "`--movie-ids 7,7`" in previewed
