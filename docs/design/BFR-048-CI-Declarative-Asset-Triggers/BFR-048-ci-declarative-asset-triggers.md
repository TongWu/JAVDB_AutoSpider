# BFR-048: trigger regression tests for declarative asset changes

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B12
**Affected:** [.github/workflows/unit-tests.yml:20](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/unit-tests.yml#L20)
**Tracking issue:** [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294)
**Translation:** [中文](BFR-048-ci-declarative-asset-triggers.zh.md)

## Symptom

Static trigger analysis: isolated D1 SQL, most workflow/action YAML, and .gitattributes changes do not start the unit-test workflow. Selector rules cannot help an unstarted workflow. The separate migration header check is narrower.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
