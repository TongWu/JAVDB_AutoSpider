-- 2026-11-22: Allow AcquisitionOutcome.state = 'offloaded' (BFR-052).
-- Write-Class: additive
--
-- The PikPak bridge deletes a qB torrent (with files) once PikPak finished the
-- offline task. A PikPak-only copy is not in the library, so the row must not
-- become 'completed' (that would license a dedup purge), and it must not be
-- walked to stalled / failed by the hourly reconcile either. The new terminal
-- state 'offloaded' records it; the landing pass may still promote it to
-- in_library, which (without a completed_at) never licenses a purge.
--
-- SQLite/D1 cannot ALTER a CHECK constraint, so this rebuilds the table with
-- the standard CREATE _new -> copy -> DROP -> RENAME pattern, preserving every
-- row. The canonical DDL in the fresh-DB SQLite mirror
-- (javdb/storage/db/_db_migrations.py) already carries the new CHECK, and
-- _ensure_acquisition_outcome_offloaded_state rebuilds an existing mirror.
--
-- Apply with (after the code that writes 'offloaded' is deployed or before —
-- the new CHECK is a superset of the old one):
--   wrangler d1 execute javdb-operations --remote \
--     --file=javdb/migrations/d1/2026_11_22_acquisition_outcome_offloaded_state.sql
-- Then re-align the SQLite mirror:
--   python3 -m apps.cli.db.sync_d1_to_sqlite --apply --force-overwrite-all

CREATE TABLE AcquisitionOutcome_new (
  qb_hash       TEXT PRIMARY KEY NOT NULL,
  href          TEXT NOT NULL DEFAULT '',
  video_code    TEXT,
  category      TEXT,
  state         TEXT NOT NULL DEFAULT 'queued'
    CHECK (state IN ('queued','downloading','completed','in_library','stalled','failed','offloaded')),
  queued_at     TEXT,
  completed_at  TEXT,
  landed_at     TEXT,
  last_seen_at  TEXT,
  session_id    TEXT,
  state_changed_at TEXT
);
INSERT INTO AcquisitionOutcome_new
    (qb_hash, href, video_code, category, state, queued_at, completed_at,
     landed_at, last_seen_at, session_id, state_changed_at)
SELECT qb_hash, href, video_code, category, state, queued_at, completed_at,
       landed_at, last_seen_at, session_id, state_changed_at
FROM AcquisitionOutcome;
DROP TABLE AcquisitionOutcome;
ALTER TABLE AcquisitionOutcome_new RENAME TO AcquisitionOutcome;

CREATE INDEX IF NOT EXISTS idx_acq_outcome_state ON AcquisitionOutcome(state);
CREATE INDEX IF NOT EXISTS idx_acq_outcome_video_code ON AcquisitionOutcome(video_code);
CREATE INDEX IF NOT EXISTS idx_acq_outcome_session ON AcquisitionOutcome(session_id);
CREATE INDEX IF NOT EXISTS idx_acq_outcome_last_seen ON AcquisitionOutcome(last_seen_at);
CREATE INDEX IF NOT EXISTS idx_acq_outcome_state_changed
  ON AcquisitionOutcome(state_changed_at);
