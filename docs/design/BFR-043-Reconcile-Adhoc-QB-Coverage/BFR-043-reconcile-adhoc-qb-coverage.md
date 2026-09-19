# BFR-043: include ad hoc qB before inferring absent downloads

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B07
**Affected:** [javdb/ops/reconcile/service.py:160](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/ops/reconcile/service.py#L160)
**Tracking issue:** [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289)
**Translation:** [中文](BFR-043-reconcile-adhoc-qb-coverage.zh.md)

## Symptom

All active outcomes are compared with only the primary qB snapshot. A synthetic active ad hoc outcome becomes failed with errors=[] after the missing threshold. Endpoint construction at 254-265 ignores ad hoc settings; no live qB was queried.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
