-- 2026-09-21: Make the additive RunEventSummary projection replay-safe (BFR-047).
-- Write-Class: additive
--
-- Apply with:
--   wrangler d1 execute javdb-reports --remote \
--     --file=javdb/migrations/d1/2026_09_21_add_run_event_summary_idempotency.sql
--
-- D1 batches the statements in a request atomically, but distinct HTTP
-- requests are not one transaction.  The applied-event ledger is the durable
-- idempotency boundary; EventConsumerCursor.generation fences stale runs after
-- an explicit replay reset.
--
-- Upgrade order: apply this file, then deploy the consumer that writes the
-- ledger.  Do not run the pre-upgrade `apps.cli.ops.events` consumer in
-- between: it advances the cursor without ledger rows, so the next rebuild of
-- those sessions would drop its contributions.  If it did run, deploy the new
-- consumer and run `python3 -m apps.cli.ops.events --replay` once.

ALTER TABLE EventConsumerCursor
  ADD COLUMN generation INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS RunEventSummaryAppliedEvent (
  consumer   TEXT NOT NULL,
  generation INTEGER NOT NULL,
  event_seq  INTEGER NOT NULL,
  session_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  PRIMARY KEY (consumer, generation, event_seq)
);

-- Each page rebuilds only its sessions within the current generation.
CREATE INDEX IF NOT EXISTS idx_run_event_summary_applied_session
  ON RunEventSummaryAppliedEvent (consumer, generation, session_id, event_type);

-- Preserve an already-consumed projection when upgrading a live database.
-- The cursor is the durable boundary: events at or below it contributed to the
-- pre-upgrade summary, so seed their current-generation ledger identities
-- before an ordinary incremental consumer rebuilds any session's summary rows.
INSERT OR IGNORE INTO RunEventSummaryAppliedEvent
  (consumer, generation, event_seq, session_id, event_type)
SELECT 'run_event_summary', cursor.generation, event.seq,
       event.session_id, event.event_type
FROM PipelineEvent AS event
JOIN EventConsumerCursor AS cursor
  ON cursor.consumer = 'run_event_summary'
WHERE event.seq <= cursor.last_seq;
