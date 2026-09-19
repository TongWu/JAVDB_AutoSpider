# BFR-044: propagate saved configuration overrides to launched CLI jobs

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B08
**Affected:** [apps/api/services/config_service.py:247](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/apps/api/services/config_service.py#L247)
**Tracking issue:** [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290)
**Translation:** [中文](BFR-044-api-override-cli-propagation.zh.md)

## Symptom

PUT-equivalent update returns ok and API config reads a synthetic new QB_URL. The central accessor and an actual isolated Python child still read old config.py; _spawn_job passes no merged environment/config snapshot. Affects Python local execution, not proven for the separate Worker backend.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
