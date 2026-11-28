# BFR-045: delete pending history from the history database on session commit

**Status:** In review — candidate repair implemented; independent review and paired landing pending
**Date:** 2026-09-19
**Last updated:** 2026-09-22
**Severity:** Medium (P2)
**Audit item:** B09
**Affected:** [javdb/storage/sessions/commit.py:214](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/storage/sessions/commit.py#L214)
**Tracking issue:** [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291)
**Translation:** [中文](BFR-045-drop-pending-database-routing.zh.md)

## Symptom

With separate reports and history databases, Python `drop_pending` raised `no such table: PendingMovieHistoryWrites` and left the staged rows untouched. The global test fixture collapses the logical databases into one file, which hid the routing error.

The Web Worker had the inverse integrity failure: it caught missing-table errors from the authoritative history batch and continued to the reports update. A schema that had only one Pending table could therefore report the session as committed even though the atomic delete failed and pending history remained.

## Root Cause

Python `commit_session()` read `ReportSessions` through the reports boundary, then reused that reports path for deletes from `PendingMovieHistoryWrites` and `PendingTorrentHistoryWrites`. Those tables belong to the history boundary. The status update already followed the deletes, but the incorrect delete route meant the intended operation never reached the authoritative staged history rows.

A follow-up review found a second non-strict dual gap after a successful history delete. The reports status primitive used a new `DualConnection`; when its D1 `UPDATE` failed, the connection recorded drift but returned the SQLite row count, committed the SQLite mirror, and let `commit_session()` report success while authoritative reports D1 remained `in_progress` or `finalizing`.

The same SQLite-first `DualCursor.rowcount` also leaked into the successful response. When the two Pending mirrors had already drifted, `pending_dropped` described SQLite even though D1 is authoritative, so it could report rows that only existed locally or omit rows deleted from D1.

The pre-delete lifecycle check had the same authority gap on reads. `DualConnection.execute()` falls back to SQLite when a D1 read fails, so an authoritative `failed` session could be mistaken for an `in_progress` mirror; both Pending table families were then deleted before the later conditional reports update exposed the mismatch.

A final review found that ordinary pending promotion still left the first internal `in_progress -> finalizing` reports transition non-strict. A swallowed D1 write failure could commit SQLite as `finalizing`, while the next internal transition observed authoritative D1 as `in_progress`, committed D1 only, and let the outer idempotent transition return success against an already-committed authority. The result falsely reported `committed` with the SQLite mirror permanently at `finalizing`.

The Worker routed deletes to `HISTORY_DB`, but treated `no such table` as a harmless fresh-schema condition. That exception is not safe at the commit boundary: it is indistinguishable from an asymmetric or incomplete authoritative schema, and suppressing it allowed the reports transition after a failed D1 batch.

## Fix

External review of `b1cda67023b6ba0b43bb1a0cf0077b0e2c41b4e9` (thread `discussion_r4067535529`) invalidated the assumption that one `batch_execute()` call always means one atomic D1 request. With `D1_BATCH_LIMIT=1`, the access port split the two deletes: the first committed, the second failed permanently, and reports remained untransitioned with partial authoritative history loss. The bounded repair requires an explicit `atomic=True` option through `DualConnection`, `D1Connection`, and `D1AccessPort`, sending the entire two-statement history delete as one request regardless of the general batch limit. Ordinary batching keeps its configured chunking; atomic calls never fall back to individual D1 statements. Transport retries and retry provenance remain unchanged, so a lost response still fails closed before accepting a deletion count. A transactional SQL transport regression covers both legal reports prestates, D1-only/strict/non-strict dual, permanent second-statement failure, explicit corrected retry, and batch limits 1 and 50.

The review of `4630a60046752b16d2c90c3028addfbbb306f639` exposed a remaining history-delete response gap: an atomic delete may commit, lose its response, and return retry counts `[0, 0]`. Those counts cannot reconstruct the first attempt. The bounded repair contract is to reject every retry-qualified authoritative history-delete result before reports transition, roll back the SQLite history transaction, and leave reports at its legal prestate. A later explicit call may perform scoped no-op D1 deletes, converge the mirror, and report only that call's truthful count. No lost count is inferred from SQLite, pre-counts, or current absence.

The history-delete regression uses production `D1Connection` / `D1AccessPort` retries and real dual transactions, replacing only HTTP with a transactional SQL authority. Across both legal prestates and D1-only/strict/non-strict dual, source-valid RED failed 12 retry cases while six fault-disabled controls passed; the guard makes all 18 pass. Disabling only that guard restores the same 12 failures, and byte-exact restoration makes all 18 pass again. Tests prove atomic `[2, 1] -> [0, 0]` commit-then-timeout, rejection even when the retry returns positive counts, no reports update, mirror rollback, explicit replay convergence with truthful zero, unrelated-row preservation, and late-row protection after commit (including forced replay). The fault-disabled control reports the authoritative three deletions despite only two mirror rows.

The ambiguous-response repair distinguishes a successful conditional D1 update whose response was lost from a genuine zero-row race. The access port retains per-result retry provenance; only a retried zero-row result may trigger a direct D1 read-back. Recovery requires the requested session identity, pending write mode, and exact target state, with a valid authoritative timestamp for committed sessions. Only the SQLite mirror may be aligned to that verified state and timestamp, inside the existing transaction. Read failures, invalid authority, other states, and zero rows without retry provenance remain errors. This supersedes the earlier assumption that every zero-row response proves the transition did not land. Exhausted retries still fail closed; this is not a general repair of pre-existing drift.

The real `D1Connection` / `D1AccessPort` retry-loop regression initially failed seven lost-response cases while 23 controls passed. The expanded 34-case suite covers all three legal transition primitives, strict and non-strict dual, D1-only, genuine races, invalid authority, full commit calls, and preservation of late Pending rows on replay. Removing only the retry-provenance assignment reproduces 11 failures with 23 controls passing; byte-exact restoration restores the repair. These are local repair checks, not an independent exact-head PASS.

Python `commit_session()` now opens `HISTORY_DB_PATH` for `drop_pending` deletes and preserves the history-delete-before-reports-transition order. When the history connection supports `batch_execute`, both deletes are submitted with `atomic=True` so D1 performs one atomic history batch even when `D1_BATCH_LIMIT=1`. In non-strict dual mode, the operation compares the history `DualConnection`'s D1 failure count before and after that batch; a new authoritative D1 failure raises `RuntimeError` inside the history context, rolls back the SQLite mirror, and refuses the reports transition. A retry safely handles rows already deleted by a prior uncertain D1 request.

The subsequent committed transition now opts into the same fail-closed check inside its own reports transaction. A new reports D1 failure raises before context exit, so the SQLite reports update rolls back to its original `in_progress` or `finalizing` state. History deletion remains complete by design; retry performs no-op scoped deletes and then commits reports on both backends. Other non-strict dual writes retain their existing behavior.

For an ordinary response-bearing delete in dual mode, `pending_dropped` is summed from each batch result's D1 cursor instead of the SQLite-facing `DualCursor.rowcount`; missing or invalid authoritative counts fail closed. In both D1-only and dual mode, `response_retried` now rejects the result before reports transition, regardless of whether the returned count is zero or positive. SQLite-only behavior is unchanged. This deliberately fails closed even if the first timed-out attempt did not commit, because the response does not durably prove that fact.

The dual-mode pre-delete check now reads `ReportSessions` directly from reports D1, never through the fallback facade, and compares the resulting identity, write mode, and status with the SQLite mirror. A D1 read error, missing or malformed authoritative row, illegal authoritative lifecycle edge, mirror read error, or mirror disagreement fails closed before history is opened. SQLite-only and D1-only reads keep their existing behavior.

Both internal reports transitions used by ordinary pending promotion now require an authoritative write. The `in_progress -> finalizing` primitive snapshots the D1 failure count and rejects a new failure or unverified non-one authoritative row inside the reports transaction; the existing finalizing-to-committed path receives the same requirement. The source-valid fault injection of the first reports D1 transition now raises and leaves both mirrors at `in_progress`; the disabled-fault control commits both mirrors.

The Worker now fails closed on every `HISTORY_DB.batch()` error, including a missing table. It returns HTTP 500 with the canonical top-level `{ "error": { "code": "commit.failed", "message": ... } }` envelope and does not update reports. Once the schema is repaired, retry deletes both Pending table families atomically and commits the session. Requests for an already committed session return HTTP 200 with `pending_dropped: 0` before any delete or reports write, so a lost-response retry neither removes late rows nor changes the original `CommittedAt`.

The Python API uses the same top-level `commit.failed` envelope, and the shared OpenAPI artifact declares the HTTP 500 response. The existing frontend error extraction already reads `error.message`; no client fallback was required.

Focused regressions cover split SQLite databases, both Pending table families, unrelated sessions, delete-before-status ordering, D1-capable atomic batch submission, fail-closed authoritative history and reports D1 errors, the first internal pending-promotion reports transition, authoritative pre-state read failure and mirror disagreement, missing or malformed authoritative rows, authoritative delete counts under mirror drift, both legal reports source states, asymmetric Worker schemas, corrected-schema retry, and duplicate/lost-response replay. Cross-repository contract tests assert HTTP 500, `commit.failed`, and the shared envelope. The repaired B09 production-profile scenario now runs as an ordinary passing test rather than a strict expected failure.

## Side Effects

The success request and response remain compatible. The failure envelope is intentionally normalized to the frontend-compatible top-level shape. The Worker's existing reports-update failure response remains `207 partial_failure`, because pending deletion has already succeeded in that distinct case. The MCP action continues returning `commit_session failed` and recording an audit failure event.

Candidate provenance for this atomic-batch repair:

- CICD PR [#315](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/315) includes main `e100d387b3c24b4a8f9c1c1e2ff2684cd404563f`. This repair starts from exact head `b1cda67023b6ba0b43bb1a0cf0077b0e2c41b4e9`; the durable repair report records the final pushed head and any subsequent main integration.
- External thread `discussion_r4067535529` identified the split-batch defect on that head. A fresh independent review of the repaired head is still required; this record claims no exact-head PASS.
- Web PR [#54](https://github.com/TongWu/JAVDB_AutoSpider_Web/pull/54) stays at `4513576a12d8843a1b3d2f3decc0ed3595899adf`. This repair changes Python batch submission only; no HTTP response, OpenAPI artifact, or Worker source change is needed.
- Web's main-based generated-contract check is still failing pending publication sequencing. Neither paired PR is merged and issue #291 remains open.

The BFR has been restored to the active design directory while independent review and paired landing remain pending. The repair report records the final pushed SHA; candidate implementation and local tests do not constitute approval, merge, or issue closure.

## Follow-Up

- [x] Implement and verify the Python history-boundary plus authoritative history/reports D1 failure repair.
- [x] Implement and verify the Worker missing-table fail-closed and corrected-schema retry repair.
- [x] Make already-committed Worker requests idempotent without pending deletes or `CommittedAt` changes.
- [x] Align the Python and Worker `500 commit.failed` envelope and shared OpenAPI contract.
- [x] Report ordinary response-bearing dual-mode pending deletion counts from authoritative D1 and retire the repaired B09 strict xfail.
- [x] Reject retry-qualified D1-only/dual history-delete counts before reports transition; verify mirror rollback, explicit replay, ordinary counts and late-row protection with real transport retries and causal ablation.
- [x] Gate dual-mode pending deletion on a direct, mirror-consistent authoritative reports read.
- [x] Make both internal pending-promotion reports transitions fail closed on a new authoritative D1 failure.
- [x] Recover a retried zero-row reports transition only from a verified authoritative target and preserve D1's original `CommittedAt` in the mirror.
- [x] Restore the active bilingual record, current branch provenance, and incoming links.
- [ ] Obtain independent review of the exact repaired CICD head and unchanged paired Web head.
- [ ] Resolve paired publication sequencing and revalidate Web's main-based generated-contract gate.
- [ ] Complete coordinator-owned paired landing, final BFR archival, and issue closure.

PRs #315 and #54 already exist. Their descriptions and review threads were not edited by this repair; independent review, merge, and issue closure remain coordinator-owned.
