# BFR-049: propagate Git helper failure through the result adapter

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B13
**Affected:** [javdb/workflow/git_side_effects.py:37](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/workflow/git_side_effects.py#L37)
**Tracking issue:** [#295](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/295)
**Translation:** [中文](BFR-049-git-failure-result-propagation.zh.md)

## Symptom

The real adapter ignores helper False and returns committed=True,error=None. Mocked only the helper return; no Git mutation/network access. Helper logs may still contain an error.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#295](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/295).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
