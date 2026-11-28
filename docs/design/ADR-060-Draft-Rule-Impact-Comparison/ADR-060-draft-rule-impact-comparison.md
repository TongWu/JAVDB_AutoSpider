# ADR-060: compare unsaved draft rule impact against retained metadata

**Status:** Proposed — number reserved; design not accepted
**Date:** 2026-09-19
**Audit opportunity:** N01
**Tracking issue:** [#299](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/299)
**D1 Write Class:** n/a for this reservation; classify any proposed writes during design
**Related Implementation Plans:** None allocated
**Translation:** [中文](ADR-060-draft-rule-impact-comparison.zh.md)

## Context

Compare unsaved draft rules with current rules over retained MovieMetadata, including changed decisions, reasons and unknown metadata. Do not save rules or trigger downloads. This extends beyond ADR-040 saved-rule overlay and CRUD.

The issue documents the scope boundary against existing plans at audited commit `2e4c96718017474d64c957466afec57fd716d32c`.

## Decision

No design decision has been accepted. This record reserves the number and identifies the proposed initiative. Options, trade-offs and final acceptance criteria remain to be resolved through the linked issue.

## Consequences

No implementation or runtime behavior change is included. The expected benefit, design questions and constraints are recorded in the issue; they remain proposals.

## Implementation Roadmap

No IMP is allocated. Define phases only after the design is accepted. Shared API, SQL or auth changes must coordinate with the web backend; new storage must respect D1 authority.

## References

- [#299](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/299) — scope, existing-plan differentiation, design questions and proposed acceptance criteria.

## Status Log

- 2026-09-19: Reserved from audit opportunity N01 at the user's request. Proposed only; no implementation authorization or accepted design is implied.
