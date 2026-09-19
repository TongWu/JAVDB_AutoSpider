# BFR-041: avoid native panics when UTF-8 crosses prefix boundaries

**Status:** Open — number reserved; fix not implemented
**Date:** 2026-09-19
**Severity:** High (P1)
**Audit item:** B05
**Affected:** [javdb/rust_core/src/scraper/common.rs:193](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/rust_core/src/scraper/common.rs#L193)
**Tracking issue:** [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287)
**Translation:** [中文](BFR-041-rust-utf8-prefix-panic.zh.md)

## Symptom

Four native cases at byte offsets 3000/5000/50000 panic; an ASCII control passes. common.rs:208 and scraper/tag_parser.rs:28,38 are also affected. The locally compiled PyO3 exception derives from BaseException rather than Exception.

## Root Cause

The issue records the audited cause, source permalinks, reproduction and evidence limits at commit `2e4c96718017474d64c957466afec57fd716d32c`. This file reserves the BFR number; it is not a completed retrospective.

## Fix

Not implemented. The issue contains the repair scope and acceptance criteria.

## Side Effects

Not assessed; no repair has been applied by this reservation.

## Follow-Up

- [ ] Implement and verify the scoped repair tracked in [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287).
- [ ] Replace this reservation with the completed root-cause/fix record in both languages, link the fixing PR and set the appropriate status.
