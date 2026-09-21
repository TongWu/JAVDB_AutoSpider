# BFR-049: propagate Git helper failure through the result adapter

**Status:** Fixed
**Date:** 2026-09-21
**Severity:** Medium (P2)
**Audit item:** B13
**Affected:** `javdb/workflow/git_side_effects.py`, `javdb/integrations/qb/uploader/service.py`, `javdb/integrations/pikpak/bridge/service.py`
**Tracking issue:** [#295](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/295)
**Translation:** [中文](BFR-049-git-failure-result-propagation.zh.md)

## Symptom

With Git credentials present, `commit_workflow_outputs()` returned
`GitCommitResult(committed=True, skipped_reason=None, error=None)` when
`git_commit_and_push()` had completed normally but returned `False`. A caller
could therefore not distinguish a failed Git publication from a successful one.
The isolated reproduction mocked only that helper result, so it performed no
Git mutation, credential use, or network request.

## Root Cause

`javdb.infra.git_helper.git_commit_and_push()` owns a boolean result contract:
it catches its operational failures, logs them, and returns `False`. The
workflow wrapper was annotated as returning `None` and discarded that boolean;
the adapter only treated a raised exception as failure and unconditionally
constructed a success result after any non-raising call. The qB uploader and
PikPak bridge invoked the adapter without retaining its structured result, so
they had no local failure signal to report.

## Fix

- Made `_git_commit_and_push()` preserve the helper's `bool` return value and
  made the adapter contract explicit: `True` yields `committed=True`; `False`
  yields `committed=False`, `skipped_reason=None`, and the actionable stable
  error `git-commit-and-push-failed`.
- Preserved the existing credential gate (`missing-credentials`) and the
  unexpected-exception result (`error=str(exc)`). The helper's existing logging
  remains intact.
- Updated the qB uploader and PikPak bridge callers to retain the adapter
  result and log a warning when it carries an error. They add no retry, Git
  command, or state mutation; a Git failure remains visible without changing
  their established run result semantics.
- Added the helper-`False` regression test alongside the success,
  credential-skip, and raised-exception cases. The direct qB caller test now
  asserts that the structured failure is reported as a warning.

## Side Effects

The repair changes only result propagation and caller observability. A helper
failure after a local commit may still leave that local commit in place, as
before; this record does not infer local/remote publication success beyond the
helper's boolean outcome.

## Verification

The new regression first failed against the unmodified adapter: the helper's
`False` produced `committed=True, error=None`. After the repair,
`pytest tests/unit/test_workflow_git_side_effects.py tests/unit/test_uploader_acquisition_queued.py tests/unit/test_adr036_p2_emit_torrent_queued.py tests/unit/test_pikpak_bridge.py -q`
passed: 45 passed.

## Follow-Up

- [x] Preserve the helper boolean result through the workflow adapter.
- [x] Cover helper success, `False`, credential skip, and raised exception.
- [x] Surface adapter errors at both affected integration callers without retry
      or added Git mutation.
- [x] Fixing PR: [#308](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/308).
