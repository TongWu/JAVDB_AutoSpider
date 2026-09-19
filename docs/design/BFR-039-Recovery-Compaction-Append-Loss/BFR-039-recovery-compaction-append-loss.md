# BFR-039: prevent recovery compaction from losing concurrent appends

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** High (P1)
**Audit item:** B03
**Affected:** [javdb/storage/d1_recovery.py:546](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/storage/d1_recovery.py#L546)
**Tracking issue:** [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285)
**Translation:** [中文](BFR-039-recovery-compaction-append-loss.zh.md)

## Symptom

A real deterministic thread interleaving erases a queued recovery event from both active and processed journals. The real commit recovery gate subsequently passes. Requires enabled recovery outbox and concurrent producer/compactor; D1-only original requests still fail.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
