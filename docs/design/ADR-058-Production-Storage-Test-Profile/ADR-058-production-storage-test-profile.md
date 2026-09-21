# ADR-058: Production storage semantics test profile

**Status:** Accepted
**Date:** 2026-09-22
**Audit opportunity:** E01
**Tracking issue:** [#297](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/297)
**D1 Write Class:** No production writes; synthetic authoritative history/session, additive event projection, and diagnostic recovery fixtures only.
**Related Implementation Plans:** [IMP-ADR058-01](IMP-ADR058-01-production-storage-profile.md)
**Translation:** [中文](ADR-058-production-storage-test-profile.zh.md)

## Context

The global unit fixture aliases history/reports/operations to one SQLite file. SQLite transactions also hide partial persistence across D1 requests. Audit B03 (#285), B09 (#291), and B11 (#293) escaped 52 focused passing tests. This profile complements ADR-037 HTTP/qB scenarios and ADR-018/055 SQL contracts; their replacement and the three production fixes are out of scope.

The PO accepted the design baseline in the issue-297 dispatch: physically separate databases, migration-derived schemas, request persistence and bounded batches, deterministic controls, initial B03/B09/B11 scenarios, and a roughly three-minute PR budget with longer scenarios scheduled.

## Options

1. Extend the shared SQLite fixture: cheapest, but preserves routing and transaction blind spots.
2. Add an offline D1-shaped profile (selected): fast, deterministic, explicit fidelity limits, no credentials.
3. Use remote D1 on each PR: greater service fidelity, but needs credentials and network and cannot deterministically schedule failure boundaries.

## Decision

### Isolation and schema ownership

Create an opt-in `tests/storage_profile/` suite with three distinct temporary files named history, reports, and operations. Override the inherited single-file fixture only in this directory. Route by explicit logical names; reject unknown names and never ATTACH databases. Block outbound sockets in this profile.

D1 migrations remain the schema authority. The initial supported table subset comes from CREATE TABLE/INDEX statements in the maintained 2026-05-13 table-rebuild migrations (rename `_new` bootstrap table identifiers to their final names; omit retired audit tables and migration DML). Replay the maintained event-spine and CommittedAt migrations verbatim afterwards. This bootstraps empty fixtures, not a full historical migration replay or a claim of complete live schema coverage. Record the selected tables/migrations in one test-owned manifest; extending scenario coverage requires extending that manifest and its schema assertions, never copying column DDL from SQLite initialization.

### Adapter contract

Expose `execute`, `executemany`, `batch_execute`, `commit`, `rollback`, `close`, dictionary rows and D1Cursor metadata. One request persists independently. A bounded batch is atomic only inside one physical database; lists above the configurable 1..50 statement limit split into requests, and earlier chunks survive later failures. `commit`/`rollback` cannot undo persisted requests. Reject explicit transaction/ATTACH SQL so callers cannot accidentally acquire cross-request or cross-database atomicity. Unsupported policy/buffering surfaces fail visibly rather than pretending to emulate the entire D1AccessPort.

### Faults and schedules

Use a shared control object with one-shot named checkpoints, SQL/logical-database matching and hit counts: before execution, after persistence before acknowledgement, and caller-installed checkpoints before cursor/status progress and journal rotation. Callbacks can use Events/Barriers with bounded waits; no sleeps determine race order. SQL failures roll back only their current request. Faults after persistence leave data readable through another connection.

### Initial scenarios and causal evidence

Exercise actual session commit routing (B09), RunEventSummaryConsumer/repositories (B11), and recovery compaction plus the real D1 recovery gate (B03). Distinguish authoritative pending/session invariants from additive projection counts and diagnostic journal state. B09 must fail on a wrong reports route; B11 must detect a duplicate after a persisted increment and failed cursor write; B03 must detect a dropped append at the rotation boundary and a falsely open recovery gate.

Production fixes remain owned by their linked issues. On an unfixed base, use narrowly scoped strict expected-failure cases with issue IDs and exact exception classes; unexpected success requires removing the marker when the fix lands. `--runxfail` exposes raw invariant failures. Positive controls and fault-disabled runs must pass. Never turn an unrelated setup failure into an expected failure. Historical faulty schedules remain reproducible even after fixes, where needed for causal evidence.

### Local and CI profile

Document `python -m pytest tests/storage_profile -m "not storage_extended"`. Keep the existing unit fixture unchanged. A dedicated PR/push workflow covers storage, consumer, migration and profile changes; give the test step a three-minute timeout and the job a separate setup allowance. A scheduled/manual extended lane explores a larger deterministic batch/fault matrix, with a bounded ten-minute test step. CI timings are measured locally and later on hosted runners; the budget is a ceiling, not a claim about unexecuted CI.

## Consequences and limits

No runtime API, production schema, data or web-backend changes. SQLite supplies SQL execution only, behind request boundaries. This fake does not certify Cloudflare service behavior, HTTP retries, JSON numeric conversion, live schema alignment, network timing, queue/recovery policy handling, or cross-database transactions. Real D1 contract/rehearsal work stays separate. Selected migration changes are consumed automatically; unsupported new tables are an explicit profile extension.

## Acceptance and roadmap

- Three distinct files with wrong-database access failures and migration-backed TEXT SessionIds.
- Before/after persistence failures, batch rollback/chunk survival, D1 result shape and deterministic schedule controls tested.
- B03/B09/B11 real-code invariants plus causal controls; known failures remain visible and issue-linked.
- Paired developer handbook, fast bounded CI and scheduled extended cases.
- English-only IMP in this folder, RED/GREEN and causal evidence in the dispatch report.

## Status log

- 2026-09-19: Number reserved; no accepted design.
- 2026-09-22: Accepted PO baseline recorded and scoped to the offline profile; production fixes remain separate.
