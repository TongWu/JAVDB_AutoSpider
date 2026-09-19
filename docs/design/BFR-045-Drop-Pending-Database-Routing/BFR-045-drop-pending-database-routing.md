# BFR-045: delete pending history from the history database on session commit

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B09
**Affected:** [javdb/storage/sessions/commit.py:214](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/storage/sessions/commit.py#L214)
**Tracking issue:** [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291)
**Translation:** [中文](BFR-045-drop-pending-database-routing.zh.md)

## Symptom

Two isolated physical databases reproduce no such table: PendingMovieHistoryWrites and leave the staged history row. The global test fixture collapses logical databases into one file and hides this routing error.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
