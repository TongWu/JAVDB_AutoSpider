# BFR-050: capture Sentinel exit codes before errexit aborts the step

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B14
**Affected:** [.github/workflows/SiteContractSentinel.yml:99](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/SiteContractSentinel.yml#L99)
**Tracking issue:** [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296)
**Translation:** [中文](BFR-050-sentinel-exit-code-capture.zh.md)

## Symptom

Exact extracted shell under bash -e with an inert canary stub exits 4 before setting exit_code. Its explicit intent is to classify 4 as detected drift and complete normally. Existing incident writes would not be undone.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
