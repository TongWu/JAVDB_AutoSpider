# BFR-038: preserve WeeklyDedup dry-run intent in the child migration

**Status:** Fixed
**Date:** 2026-09-19
**Fixed:** 2026-09-21
**Severity:** High (P1)
**Audit item:** B02
**Affected:** `.github/workflows/WeeklyDedup.yml` reusable `align-inventory-history` call
**Tracking issue:** [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284)
**Translation:** [中文](BFR-038-weekly-dry-run-propagation.zh.md)

## Symptom

A manual `WeeklyDedup` dispatch using the default `dry_run=true` completed the dedup job and then invoked `Migration.yml` with `dry_run=false` and a fabricated `I-UNDERSTAND` acknowledgement. The child defaulted `align_enqueue_qb` to true, producing an alignment argv without `--dry-run` and with `--align-enqueue-qb`. No production run was performed while diagnosing or repairing this defect; `align_execute_delete` remained false.

## Root Cause

The parent reusable-workflow call hard-coded `dry_run: false` and `confirm_production: 'I-UNDERSTAND'`, instead of preserving manual dispatch inputs. Its omission of `align_enqueue_qb` inherited Migration's true default. This was safety-critical because the alignment implementation's qB enqueue branch is controlled by `--align-enqueue-qb` independently of `--dry-run`; passing only `--dry-run` would still leave an external qB side effect enabled.

## Fix

The parent now resolves the reusable child inputs by event type:

- Manual preview forwards `dry_run=true`, forwards no acknowledgement, and explicitly sets `align_enqueue_qb=false`.
- Manual real execution forwards the operator-provided acknowledgement and retains qB enqueue only with `dry_run=false`; the existing parent guard still rejects a missing or incorrect acknowledgement.
- Scheduled execution remains a deliberate real operation. It passes `dry_run=false`, qB enqueue enabled, and its workflow-owned acknowledgement because a scheduled event has no operator inputs.

`tests/unit/test_workflow_weekly_dedup_dry_run.py` loads the parent and child workflows, checks the child `workflow_call` defaults, resolves each event scenario, and executes the checked-in child argv-builder shell with `python3` replaced by an argv printer. The preview assertion requires `--dry-run` and rejects `--align-enqueue-qb`; both real scenarios require the inverse.

## Side Effects

Manual previews still produce their existing non-mutating dedup scan/report outputs and now run alignment only as a non-enqueue preview. Scheduled behavior and manual acknowledged real behavior keep the prior real alignment and qB upgrade-enqueue semantics. `Migration.yml` was not changed: its reusable defaults remain available to other callers, while this caller explicitly overrides the unsafe combination for a preview.

## Follow-Up

- [x] Implement and verify the scoped repair tracked in [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284).
- [x] Replace the bilingual reservation with the completed root-cause and fix record.
- [x] **Fixing PR:** [#302](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/302).
