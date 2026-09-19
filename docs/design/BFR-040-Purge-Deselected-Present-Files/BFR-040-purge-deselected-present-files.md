# BFR-040: preserve present deselected files during missing-files purge

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** High (P1)
**Audit item:** B04
**Affected:** [javdb/integrations/qb/purge_missing_files.py:60](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/integrations/qb/purge_missing_files.py#L60)
**Tracking issue:** [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286)
**Translation:** [中文](BFR-040-purge-deselected-present-files.zh.md)

## Symptom

A present 7 GiB file with priority=0 is ignored. The actual purge service calls delete_files=True on the whole torrent in the isolated fake scenario. No real files were deleted.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
