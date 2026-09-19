# BFR-037: redact all sensitive fields from readonly configuration responses

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** High (P1)
**Audit item:** B01
**Affected:** [apps/api/services/context.py:37](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/apps/api/services/context.py#L37)
**Tracking issue:** [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283)
**Translation:** [中文](BFR-037-readonly-config-secret-exposure.zh.md)

## Symptom

SENSITIVE_KEYS omits 12 configured sensitive fields. A readonly HTTP request gets synthetic secrets with include_secrets=false; using that synthetic signing key produces an accepted admin token. Requires the Python API and affected values in config.py or the override store. No real secrets were read.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
