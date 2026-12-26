# IMP-ADR068-01: Dead Torrent Replacement

**Status:** Completed (first scheduled run not yet checked)
**Related:** [ADR-068](ADR-068-dead-torrent-replacement.md)

**Goal:** Fetch another torrent for a movie whose torrent PikPak cannot reach, and
clean up the old one once the new one has finished.

**Approach:** Two read-only queries on the operations DB decide what is dead and what
has finished. The spider and the PikPak bridge both use them. No schema change.

## Task 1: Queries in `AcquisitionOutcomeRepo`

- `list_dead_torrents() -> dict[str, str]`: `{torrent hash: upper-case video code or ''}` (D1).
- `obtained_by_video_code(codes) -> dict[str, str]`: `{upper-case code: queued_at of the
  newest finished torrent}`. The value is `''` for a movie that is only `in_library`.
  Finished: `completed`, `offloaded`, a completion at or after `queued_at`, or a
  `success` row in `PikpakHistory`.
- Verify: `pytest tests/unit/test_dead_torrents.py -k repo`

## Task 2: Spider

- `javdb/spider/services/dead_torrents.py`
  - `load_dead_torrents()`: empty without DB storage or when the read fails.
  - `release_dead_torrents(history, dead, inventory) -> list[dict]`: removes the dead
    torrents of D5 movies from the history (D3, D4), logs the movies given up on (D8)
    and returns index entries for the due ones, oldest visit first (D5).
- `process_detail_entries(dead_torrents=...)`: categorises the page again without the dead
  magnets.
- `--replace-dead-torrents`: adds at most 20 of the entries to phase 1 (D6).
  `DailyIngestion.yml` passes it on scheduled runs.
- Verify: `pytest tests/unit/test_dead_torrents.py tests/smoke/`

## Task 3: PikPak bridge

- `load_expired_pikpak_hashes()` also returns connection timeouts in DB mode (D2, D9).
- `_delete_replaced_dead_torrents(scanned_copies, dry_run)` runs before the
  submissions (D7). Files are deleted only when the torrent has downloaded bytes.
- Verify: `pytest tests/unit/test_pikpak_bridge_completion_gate.py`

## Task 4: Documentation

- Handbook (en and zh): `cli-reference.md`, `configuration.md`, `history-system.md`.
- `CONTEXT.md`: Dead Torrent.

## Final Check

- Full unit and smoke suites pass.
- After the first scheduled run: the spider log names the re-fetched movies, and their
  new torrents appear in the uploader step.
