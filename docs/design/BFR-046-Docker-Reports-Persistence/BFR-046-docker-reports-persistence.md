# BFR-046: persist canonical reports paths in deployment examples

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B10
**Affected:** [docker/docker-compose.yml:23](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/docker/docker-compose.yml#L23)
**Tracking issue:** [#292](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/292)
**Translation:** [中文](BFR-046-docker-reports-persistence.zh.md)

## Symptom

Static configuration verification: all five canonical /app/reports database/report paths lie outside the provided bind mounts. Recreating the default container loses local artifacts; this does not delete canonical D1 data. No container recreation performed.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#292](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/292).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
