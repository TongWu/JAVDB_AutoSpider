# BFR-042: include semantic string changes in affected-test selection

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B06
**Affected:** [scripts/ci/select_tests.py:358](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/scripts/ci/select_tests.py#L358)
**Tracking issue:** [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288)
**Translation:** [中文](BFR-042-ci-semantic-string-selection.zh.md)

## Symptom

Normalizing every string AST literal hides a committed-to-failed comparison regression. Actual selector selects two unrelated always-run contracts and omits the importing regression test. Main full tests do not protect pre-merge review.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
