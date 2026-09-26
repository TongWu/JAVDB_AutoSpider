# BFR-047: make summary projection retries idempotent after cursor failure

**Status:** Fixed
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B11
**Affected:** `javdb/pipeline/events/consumer.py`, `javdb/storage/repos/pipeline_event_repo.py`
**Tracking issue:** [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293)
**Translation:** [中文](BFR-047-event-summary-retry-idempotency.zh.md)

## Symptom

An interruption after a summary increment but before cursor advancement retried the same event and increased its count again. The impact was confined to the additive `RunEventSummary` projection; authoritative MovieHistory and the pending-history commit path were not affected.

## Root Cause

`RunEventSummaryConsumer` used `count = count + excluded.count` for each event, then issued cursor advancement as a separate request. D1 `commit()` cannot combine already-completed HTTP requests into a transaction, so a cursor failure left a durable non-idempotent increment behind.

PR #310 review found a second path to a wrong count under `STORAGE_BACKEND=dual`:

- `DualConnection` records a failed D1 write as drift and returns normally while SQLite keeps the statement. `STRICT_DUAL_WRITE` refuses only at `commit()`, after later requests have already reached D1.
- The consumer never inspected that outcome. When one D1 request chunk of a contribution page (`D1_BATCH_LIMIT`, 50 statements by default) failed, the rebuild and the cursor advance still reached D1. The next run started after the page, so the missing contributions were never retried and the authoritative D1 summary undercounted permanently.
- The same analysis found that a failed D1 cursor-row creation had the same effect: the generation fence then rejected every D1 contribution, while the later cursor upsert created the row past the page.

## Fix

Each summary contribution now has a durable identity: `(consumer, generation, event_seq)` in `RunEventSummaryAppliedEvent`. The consumer inserts contributions with `INSERT OR IGNORE`, then rebuilds the `RunEventSummary` rows of the page's sessions from the ledger, at most 90 sessions per atomic D1 `batch_execute` request because D1 caps a statement at 100 bound parameters; every D1 batch is atomic, but the design deliberately makes every cross-request boundary replay-safe instead of claiming page-wide HTTP transactionality.

The cursor advances monotonically and only when its generation still matches the generation read by the consumer. `--replay` atomically increments that generation, clears the ledger and projection, and resets the cursor; a consumer that read before the reset can neither add a current-generation contribution nor move the new cursor.

The D1 migration also backfills the current-generation ledger from `PipelineEvent` through the preserved `run_event_summary` cursor. Deployment must complete that migration before the updated consumer runs; the first ordinary incremental page then retains historical counts without requiring `--replay`. A count the original defect inflated before the upgrade is corrected when its session is next rebuilt; `--replay` corrects every session at once. The pre-upgrade consumer must not run between the migration and the deployment: it advances the cursor without ledger rows, so the next rebuild of those sessions would drop its contributions. If it did run, run `--replay` once after deploying.

Six review-driven follow-ups complete the repair:

- The migration now carries the standard `wrangler d1 execute javdb-reports` header. `POST /api/migrations/{migration_id}/run` resolves the target database only from that line, so it had refused this file with `migrations.target_db_unresolved`.
- `RunEventSummaryRepo` and `PipelineEventRepo.ensure_cursor_state()` compare `DualConnection.d1_failure_count` around each summary batch and the cursor-row creation, the pattern already used by the reports transition and rclone inventory paths. A new D1 failure raises before any rebuild or cursor advance; `get_db()` rolls SQLite back, and the retry deduplicates contributions that already reached D1. SQLite-only and D1-only connections are unchanged.
- Every page used to rebuild the whole summary: it rewrote every session's rows and scanned the whole ledger, so its cost grew with history instead of the page, and its `DELETE` and `INSERT` could reach D1 in separate requests when `D1_BATCH_LIMIT` is 1. Each page now rebuilds only its own sessions, in atomic requests, and the `(consumer, generation, session_id, event_type)` index `idx_run_event_summary_applied_session` serves that aggregate.
- `D1AccessPort` re-sends a batch whose response was lost, and `--replay` used to run `generation = generation + 1`. A re-sent replay therefore advanced D1 two generations while the dual-mode SQLite mirror advanced one, so every later mirror contribution and cursor update was fenced out without any recorded drift. The replay now moves the cursor only upward, to a fixed target one past the generation it read, and scopes both deletes to that target, so a re-run changes nothing and keeps what a consumer already contributed to the target generation.
- The replay reset and the rebuild shared one `get_db()` transaction. D1 keeps each request once it succeeds, so when a later page failed under dual mode, `get_db()` rolled the SQLite mirror back behind D1's generation. The fence then rejected every later mirror contribution and cursor update, and the exact compare-and-set also left the mirror behind on the next replay. `apps.cli.ops.events` now commits the reset before rebuilding. Because the cursor only moves up to the target, a mirror already left behind rejoins on the next `--replay`.
- `DualConnection.execute()` answers a failed D1 read from the SQLite mirror. A lagging mirror generation then made a replay compute a target D1 already held, so D1 kept its projection while the mirror was cleared, or made a consumer page write fenced contributions and advance nothing on D1. The consumer's cursor, generation and event-page reads now go through `DualConnection.execute_authoritative()`, which raises on a failed D1 read. D1 and the mirror also number events independently, so a mirror page could have keyed D1 contributions to other events.

## Side Effects

The summary remains an additive, rebuildable projection and is still outside authoritative session success. Normal concurrent `run_event_summary` consumers share the same logical owner (consumer name plus generation): duplicate event work is ignored by the unique ledger and stale progress cannot move the cursor backwards. Other consumer projections retain their existing replay path; the generation fence is scoped to this summary repair. Their cursor writes still name `generation` (always 0 for a new row) because single-file SQLite databases strip column DEFAULTs, so every `apps.cli.ops.events` consumer needs the migration applied first.

Under dual mode, a D1 write failure now fails the consumer run instead of committing progress that exists only in SQLite. The D1 summary stays at its last complete state until a retry succeeds. A `--replay` commits its reset before rebuilding, so a failed rebuild leaves the reset on both databases; re-running `--replay` rebuilds both from `seq` 0.

## Verification

- A cursor-interruption retry test proves one contribution per event after the original failure boundary.
- A SQLite-backed D1 batch double persists a nonempty first chunk of a multi-event page, interrupts the next chunk, and proves retry rebuilds exactly one contribution per event.
- Concurrent stale-consumer and replay-fence tests prove monotonic progress, no duplicate contributions, and safe rebuild after a reset.
- A real `DualConnection` over a real `D1Connection` (only HTTP replaced; each request is one transaction) fails the second contribution chunk or the cursor-row creation, in strict and non-strict modes. Before the guard, the D1 cursor reached the page end while `SessionFailed` was missing from the D1 summary. Now the run aborts, the D1 cursor stays put, and the retry leaves exactly one contribution per event on D1 and on the mirror.
- A replay batch re-sent after a lost D1 response leaves D1 and the dual-mode mirror on the same generation with the same contributions, a late re-run keeps the target generation's progress, and a fresh database starts at generation 1 once.
- Through the real `get_db()`, a replay whose first page fails on D1 leaves D1 and the mirror on the same generation, and the ordinary retry leaves both with the same cursor, contributions and summary. A mirror already a generation behind D1 rejoins on the next replay.
- A failed D1 read of the replay generation, the consumer cursor or the event page raises and leaves D1 and a lagging mirror unchanged, instead of answering from the mirror.
- A second page rewrites only its own session's summary rows; a page spanning 181 sessions rebuilds them in three atomic requests within D1's parameter limit; and a rebuild that fails at `D1_BATCH_LIMIT=1` keeps the previous summary until the retry. Both upgrade paths create the ledger index.
- The migrations endpoint applies the real file to `reports`, including its cursor-bounded backfill, and every shipped D1 migration must name exactly one target database.
- The storage semantics profile's B11 probe runs against the migration-derived schema without its xfail marker.

## Follow-Up

- [x] Implement and verify the scoped repair tracked in [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293) in [PR #310](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/310).
- [x] Complete this paired BFR with the root cause, supported D1 mechanism, concurrency guarantee, and regression evidence in [PR #310](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/310).
- [x] Declare the migration's `javdb-reports` target so the migrations endpoint can apply it (PR #310 review `discussion_r4064028860`).
- [x] Abort the consumer before rebuild or cursor advance when dual mode swallows a D1 write (PR #310 review `discussion_r4064079810`).
- [x] Rebuild only the page's sessions, in atomic D1 requests backed by a ledger index (PR #310 review `discussion_r4091947928`, `discussion_r4091947956`).
- [x] Document that the pre-upgrade consumer must not run between the migration and the deployment (PR #310 review `discussion_r4091947918`).
- [x] Make the replay reset safe to re-execute so a re-sent D1 batch cannot fence out the dual-mode mirror (PR #310 review `discussion_r4109831340`).
- [x] Commit the replay reset before rebuilding, and let a replay move a lagging dual-mode mirror up to D1's target generation (PR #310 review `discussion_r4109887160`).
- [x] Read the consumer's cursor, generation and event pages from D1 without the SQLite read fallback (PR #310 review `discussion_r4109926720`, `discussion_r4109926724`).
