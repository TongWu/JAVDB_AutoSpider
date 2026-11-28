"""BFR-052 #23: optional-step failures make the email '⚠ DEGRADED', not SUCCESS.

The qB file filter and dedup executor are continue-on-error steps, so the run
stays green; the workflow writes their outcome to logs/job_status.txt and the
email surfaces a failure as a third verdict instead of hiding it.
"""

from __future__ import annotations

import pytest

from javdb.integrations.notify.email import service as en
from javdb.integrations.notify.email.log_analysis import (
    check_optional_step_failures,
    check_workflow_job_status,
)


def _write_status(tmp_path, monkeypatch, text):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPELINE_HAS_FAILURE", raising=False)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "job_status.txt").write_text(text, encoding="utf-8")


def test_optional_step_failure_is_degraded_not_a_job_failure(tmp_path, monkeypatch):
    _write_status(tmp_path, monkeypatch, (
        "SETUP_STATUS=success\nPIPELINE_STATUS=success\n"
        "QB_FILE_FILTER_STATUS=success\nDEDUP_EXECUTOR_STATUS=failure\n"
    ))

    assert check_optional_step_failures() == ["Dedup Executor: failure"]
    assert check_workflow_job_status() == (False, [])


@pytest.mark.parametrize("outcome", ["success", "skipped", ""])
def test_optional_step_non_failure_outcomes_stay_success(tmp_path, monkeypatch, outcome):
    _write_status(tmp_path, monkeypatch, (
        f"QB_FILE_FILTER_STATUS={outcome}\nDEDUP_EXECUTOR_STATUS={outcome}\n"
    ))

    assert check_optional_step_failures() == []


def test_pikpak_step_failure_is_a_job_failure_not_degraded(tmp_path, monkeypatch):
    # The bridge step is continue-on-error; a crash that never writes the
    # 'PikPak bridge failed' log marker must still make the email FAILED.
    _write_status(tmp_path, monkeypatch, (
        "SETUP_STATUS=success\nPIPELINE_STATUS=success\nPIKPAK_BRIDGE_STATUS=failure\n"
    ))

    assert check_optional_step_failures() == []
    assert check_workflow_job_status() == (True, ["Pikpak Bridge: failure"])


def test_missing_status_file_means_no_degraded_steps(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert check_optional_step_failures() == []


def _stub_run(monkeypatch, sent, *, job_failure=False, degraded=()):
    def _capture_send(subject, body, attachments, dry_run, session_id=None):
        sent.append((subject, body))
        return True

    monkeypatch.setattr(en, "send_email", _capture_send)
    monkeypatch.setattr(en, "_resolve_default_verify_jsonl", lambda x: None)
    monkeypatch.setattr(en, "_resolve_default_health_snapshot", lambda x: None)
    monkeypatch.setattr(en, "find_proxy_ban_html_files", lambda d=None: [])
    monkeypatch.setattr(en, "extract_proxy_ban_summary", lambda *a, **k: {})
    monkeypatch.setattr(en, "analyze_spider_log", lambda p: (False, None, False))
    monkeypatch.setattr(en, "analyze_uploader_log", lambda p: (False, None, False))
    monkeypatch.setattr(en, "analyze_pikpak_log", lambda p: (False, None, False))
    monkeypatch.setattr(en, "analyze_pipeline_log", lambda p: (False, None, False))
    monkeypatch.setattr(
        en, "check_workflow_job_status",
        lambda: (True, ["Pipeline: failure"]) if job_failure else (False, []),
    )
    monkeypatch.setattr(en, "check_optional_step_failures", lambda: list(degraded))
    monkeypatch.setattr(en, "extract_spider_statistics", lambda p: None)
    monkeypatch.setattr(en, "extract_uploader_statistics", lambda p: None)
    monkeypatch.setattr(en, "extract_pikpak_statistics", lambda p: None)
    monkeypatch.setattr(en, "extract_dedup_statistics", lambda *a, **k: None)
    monkeypatch.setattr(en, "find_latest_adhoc_csv", lambda d: None)
    monkeypatch.setattr(en, "find_latest_daily_csv", lambda d: None)
    monkeypatch.setattr(en, "_load_pending_verify_records", lambda *a, **k: [])


def test_degraded_subject_and_header_when_only_optional_step_failed(monkeypatch):
    import apps.cli.notify.email as cli

    sent = []
    _stub_run(monkeypatch, sent, degraded=["Qb File Filter: failure"])

    assert cli.main(["--mode", "daily"]) == 0
    subject, body = sent[0]
    assert "⚠ DEGRADED - JavDB Daily Report" in subject
    assert "SUCCESS" not in subject
    assert "PIPELINE DEGRADED (Daily)" in body
    assert "Qb File Filter: failure" in body


def test_success_subject_unchanged_without_optional_failures(monkeypatch):
    import apps.cli.notify.email as cli

    sent = []
    _stub_run(monkeypatch, sent)

    assert cli.main(["--mode", "daily"]) == 0
    subject, body = sent[0]
    assert "✓ SUCCESS - JavDB Daily Report" in subject
    assert "DEGRADED" not in body


def test_real_failure_stays_failed_and_lists_optional_failures(monkeypatch):
    import apps.cli.notify.email as cli

    sent = []
    _stub_run(monkeypatch, sent, job_failure=True, degraded=["Dedup Executor: failure"])

    assert cli.main(["--mode", "daily"]) == 0
    subject, body = sent[0]
    assert "✗ FAILED" in subject
    assert "Dedup Executor: failure" in body


@pytest.mark.parametrize("workflow", ["DailyIngestion.yml", "AdHocIngestion.yml"])
def test_ingestion_workflows_report_optional_step_outcomes(workflow):
    """Outcomes reach job_status.txt but never the has_failure verdict."""
    from pathlib import Path

    import yaml

    path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / workflow
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]

    outputs = jobs["run-pipeline"]["outputs"]
    assert outputs["file_filter_outcome"] == "${{ steps.file_filter.outcome }}"
    assert outputs["dedup_outcome"] == "${{ steps.dedup.outcome }}"
    step_ids = {s.get("id") for s in jobs["run-pipeline"]["steps"]}
    assert {"file_filter", "dedup"} <= step_ids

    status = next(s for s in jobs["email-notification"]["steps"]
                  if s.get("name") == "Determine pipeline status")
    env = status["env"]
    assert env["FILE_FILTER_STATUS"] == "${{ needs.run-pipeline.outputs.file_filter_outcome }}"
    assert env["DEDUP_STATUS"] == "${{ needs.run-pipeline.outputs.dedup_outcome }}"
    script = status["run"]
    assert "'QB_FILE_FILTER_STATUS=%s\\n' \"$FILE_FILTER_STATUS\" >> logs/job_status.txt" in script
    assert "'DEDUP_EXECUTOR_STATUS=%s\\n' \"$DEDUP_STATUS\" >> logs/job_status.txt" in script
    assert outputs["pikpak_outcome"] == "${{ steps.pikpak.outcome }}"
    assert env["PIKPAK_STATUS"] == "${{ needs.run-pipeline.outputs.pikpak_outcome }}"
    assert "'PIKPAK_BRIDGE_STATUS=%s\\n' \"$PIKPAK_STATUS\" >> logs/job_status.txt" in script
    verdict = next(line for line in script.splitlines() if line.lstrip().startswith("if [["))
    assert "FILE_FILTER" not in verdict and "DEDUP" not in verdict and "PIKPAK" not in verdict
