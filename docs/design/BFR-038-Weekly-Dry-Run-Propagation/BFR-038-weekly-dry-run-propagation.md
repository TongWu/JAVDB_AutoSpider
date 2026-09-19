# BFR-038: preserve WeeklyDedup dry-run intent in the child migration

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** High (P1)
**Audit item:** B02
**Affected:** [.github/workflows/WeeklyDedup.yml:398](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/WeeklyDedup.yml#L398)
**Tracking issue:** [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284)
**Translation:** [中文](BFR-038-weekly-dry-run-propagation.zh.md)

## Symptom

Parent dry_run=true becomes child dry_run=false plus a fabricated production acknowledgement. Exact extracted shell constructs --align-enqueue-qb without --dry-run. No migration ran; align_execute_delete remains false.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
