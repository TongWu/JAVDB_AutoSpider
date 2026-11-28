-- 2026-11-22: Index PikpakHistory by torrent hash (BFR-052).
--
-- AcquisitionOutcomeRepo.has_completed_since reads the latest PikpakHistory
-- row per qb_hash in a correlated subquery; without this index every dedup
-- purge check scans the whole table (D1 bills rows read). (TorrentHash, Id)
-- also serves the ORDER BY Id DESC LIMIT 1. The SQLite mirror DDL
-- (javdb/storage/db/_db_migrations.py) carries the same index.
--
-- Apply with:
--   wrangler d1 execute javdb-operations --remote \
--     --file=javdb/migrations/d1/2026_11_22_add_pikpak_history_hash_index.sql

CREATE INDEX IF NOT EXISTS idx_pikpak_history_hash ON PikpakHistory(TorrentHash, Id);
