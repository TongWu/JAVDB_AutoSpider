# BFR-047: make summary projection retries idempotent after cursor failure

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B11
**Affected:** [javdb/pipeline/events/consumer.py:23](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/pipeline/events/consumer.py#L23)
**Tracking issue:** [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293)
**Translation:** [中文](BFR-047-event-summary-retry-idempotency.zh.md)

## Symptom

Real event and summary repos over isolated autocommit SQLite simulate D1 per-request persistence. A cursor-write interruption followed by retry changes one event count to two. Impact is the additive summary, not authoritative MovieHistory.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
