# BFR-050: capture Sentinel exit codes before errexit aborts the step

**Status:** Fixed
**Date:** 2026-09-19
**Fixed:** 2026-09-21
**Severity:** Medium (P2)
**Audit item:** B14
**Affected:** [.github/workflows/SiteContractSentinel.yml:99](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/SiteContractSentinel.yml#L99)
**Tracking issue:** [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296)
**Translation:** [中文](BFR-050-sentinel-exit-code-capture.zh.md)

## Symptom

Under GitHub-equivalent ``bash -e -o pipefail``, an inert canary stub returning
4 exited the step before it set ``exit_code``. The same early exit left the
output empty for code 3 and unexpected nonzero codes, even though those codes
must still fail only after the diagnostic output is exposed. Existing incident
writes are not undone by this control-flow defect.

## Root Cause

The run block enabled ``pipefail`` but relied on a comment saying not to use
``set -e``. GitHub applies ``bash -e`` to an unspecified bash shell, so the
nonzero pipeline status triggered inherited ``errexit`` before
``CODE=${PIPESTATUS[0]}``, output publication, or the explicit classifier.

## Fix

The workflow now uses ``set +e`` only around the sentinel pipeline, captures
both ``PIPESTATUS`` values before immediately restoring ``set -e``, and writes
the sentinel code before classification. A nonzero ``tee`` result now fails
with a clear log-write diagnostic even when the sentinel code is otherwise
accepted; the classifier continues to treat sentinel 0 as clean and 4 as
recorded critical drift, while 3 and every unexpected code fail. An executable
pytest regression extracts the real YAML step, runs it under
``bash -e -o pipefail`` with inert stubs, and covers sentinel 0, 4, 3, 1, and
7 plus log-write failures for accepted 0 and 4.

## Side Effects

The canary invocation and its incident semantics are unchanged: the real CLI
still receives ``--canary --json --run-id`` and ``--attempt``. Scheduling also
remains manual-only; no ``schedule`` trigger was restored.

## Follow-Up

- [x] Implement and verify the scoped repair tracked in [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296).
- [x] Replace this reservation with the completed root-cause/fix record in both languages and set the status to Fixed.
- [x] **Fixing PR:** [PR #303](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/303).
