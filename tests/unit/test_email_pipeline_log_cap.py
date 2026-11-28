"""The PikPak non-fatal failure marker is found past the pipeline-log read cap."""

import functools

from javdb.integrations.notify.email import log_analysis


def test_pikpak_marker_after_read_cap_still_flags_failure(tmp_path, monkeypatch):
    # Shrink the 10 MB cap so the marker lands beyond it without a huge file.
    monkeypatch.setattr(
        log_analysis, "_read_capped",
        functools.partial(log_analysis._read_capped, max_bytes=1024),
    )
    log = tmp_path / "pipeline.log"
    log.write_text(
        "20:00:00  Pipeline  filler line\n" * 200
        + "20:05:00 ⚠ Pipeline  PikPak Bridge failed (non-fatal): exit code 1\n",
        encoding="utf-8",
    )
    assert log.stat().st_size > 1024

    critical, message, exists = log_analysis.analyze_pipeline_log(str(log))

    assert (critical, message, exists) == (True, "PikPak bridge failed (exit code 1)", True)


def test_pikpak_marker_split_across_scan_chunk_still_flags_failure(tmp_path):
    # Newline-free log: the marker straddles the 64 KiB readline chunk boundary.
    filler = "x" * (log_analysis._MAX_SCAN_LINE_CHARS - 10)
    log = tmp_path / "pipeline.log"
    log.write_text(filler + "PikPak Bridge failed (non-fatal): exit code 1", encoding="utf-8")

    critical, message, exists = log_analysis.analyze_pipeline_log(str(log))

    assert (critical, message, exists) == (True, "PikPak bridge failed (exit code 1)", True)
