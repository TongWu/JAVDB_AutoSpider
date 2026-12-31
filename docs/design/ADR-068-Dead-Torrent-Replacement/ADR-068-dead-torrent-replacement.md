# ADR-068: Try Another Torrent When One Cannot Be Downloaded

**Status:** Accepted
**Date:** 2026-12-26
**Author:** Ted
**Related Implementation Plans:** [IMP-ADR068-01](IMP-ADR068-01-dead-torrent-replacement.md)
**D1 Write Class:** n/a (no new table, column or write path)

## Context

Some torrents cannot be downloaded by any method we have. qBittorrent does not
finish them within 3 days, so the PikPak bridge submits them to PikPak, and PikPak
fails with `Task connection timeout`. The torrent then goes back to qBittorrent.

Nothing tries another torrent of the same movie:

- The spider picks one magnet per category and drops the other candidates.
- The failed torrent stays in `TorrentHistory`, so the spider treats its category
  as owned. Only an LTX release or a torrent more than 30% larger replaces it.
- The bridge submits the same torrent to PikPak again on later runs.

Size of the problem, from `reports/pikpak_bridge_history.csv` of 2026-12-25 and
the Google Drive scan of 2026-12-21, matched by video code:

| Torrents whose newest PikPak result is a connection timeout | Count |
| --- | --- |
| Total | 78 |
| Movie not in the library, no other torrent sent to PikPak | 43 |
| Movie not in the library, another torrent sent to PikPak | 5 |
| Movie already in the library | 30 |

## Decision

Fetch the detail page of such a movie again, leave out the torrents that failed,
and let the normal selection pick the next one. The new torrent goes through the
normal spider, uploader and commit steps of the scheduled DailyIngestion.

### Approaches Considered

| Approach | Why not chosen |
| --- | --- |
| **Fetch the detail page again**, chosen | Costs one page request per movie |
| Store the other candidates at the first scrape | Needs a new D1 table, does not help movies already scraped, and misses torrents published later |

### Design Decisions

D1. **Dead torrent.** A torrent is dead when all of these hold:

- Its newest `PikpakHistory` row is a `Task connection timeout` failure, and it was
  submitted at least 8 days ago. A failure row has no time of its own; the failure is
  found on the next day, so this is about 7 days back in qBittorrent. When PikPak
  refuses the torrent at once, no submission is recorded; the 8 days then count from
  when the torrent was added to qBittorrent.
- It has no `success` row in `PikpakHistory`.
- Its `AcquisitionOutcome` is not `completed` or `offloaded` and has no completion
  time. `in_library` alone does not count: it is set by video code, so it can come
  from another torrent.

`File deleted`, `Save failed` and a full PikPak drive do not count: they say nothing
about the torrent's sources.

D2. **No second PikPak try.** After a connection timeout the bridge does not submit
that torrent again. It keeps downloading in qBittorrent without being paused.

D3. **Dead torrents are left out in every spider run,** scheduled or manual. They are
removed from the magnets on the page; otherwise the 30% size rule could replace a
smaller new torrent with the larger dead one. For the movies of D5, whatever their
last visit, they are also removed from the loaded history. For other movies they stay
in the history: a movie already in the library would otherwise be downloaded again.

D4. **Selection stays as it is.** With the dead torrent out of the history, its
category counts as missing. The next candidate of that category is taken. If there
is none, the normal rules decide whether another category is wanted.

D5. **Which movies are fetched again.** A movie qualifies when:

- it has a dead torrent;
- no other torrent of it is `completed`, `in_library` or `offloaded`, or was ever
  transferred by PikPak;
- its video code is not in the rclone inventory. Without an inventory nothing is
  fetched again;
- it has at most 3 dead torrents, that is, at most 3 replacements;
- its page was last visited at least 7 days ago. A movie with no usable candidate
  is therefore tried again every 7 days, which also finds newly published torrents.

D6. **At most 20 movies per scheduled run,** oldest visit first. They are added to
the detail pages of the normal run and share its session, CSV and rollback.

D7. **The dead torrent stays in qBittorrent until a replacement is safe.** The bridge
deletes it, with any partial files, once a torrent of the same movie that was queued
after it was added to qBittorrent is `offloaded`, and no other torrent of it is
`completed` or `in_library`: those files may still be on the qBittorrent disk under the
same path, and deleting the dead torrent would delete them. `in_library` is set by video code, so it can
mean a copy that was in the library before. If the dead torrent
finishes first, it is kept. So is a copy that was added to its qBittorrent instance less than
8 days ago. The bridge asks qBittorrent for the copy again right before
the delete. A PikPak `success` from before the replacement was queued again does not
count.

D8. **Giving up.** Movies with more than 3 dead torrents are listed in the run log
and are not fetched again.

D9. **Database mode only.** The rules need `AcquisitionOutcome`, which CSV-only mode
does not have. There, nothing changes.

## Consequences

### Positive

- A movie is no longer stuck on one torrent without sources.
- Works for movies already scraped, with no migration.
- PikPak gets no repeated submissions that fail.

### Negative

- Up to 20 more detail pages per day, about 7 minutes of fetching for one proxy at
  21 seconds per page.
- A replacement can be of lower quality: smaller, or without subtitles.
- A connection timeout can also be a temporary PikPak fault. The cost is one extra
  download, because the old torrent stays in qBittorrent until D7 applies.
- When both torrents finish, both copies are kept.
- When qBittorrent itself finished any torrent of the movie, the bridge never deletes the
  dead one. It has to be removed by hand.

## References

- [ADR-067](../ADR-067-Crawl-Pacing/ADR-067-crawl-pacing.md): time per page
- [BFR-052](../BFR-052-Production-Chain-Data-Loss-Audit/BFR-052-production-chain-data-loss-audit.md): PikPak bridge states and purge rules

## Status Log

- 2026-12-26: Proposed.
- 2026-12-26: Accepted. D1, D3, D5 and D7 made exact while reading the code: failure
  rows have no time, `in_library` is set by video code, and removing a dead torrent from
  the history of a movie already in the library would download it again.
- 2026-12-28: D1 and D7 amended after the review of the public release. A torrent that PikPak
  refuses at once has no submission time and was neither retried nor replaced. A dead torrent
  could be deleted while the finished replacement was still on the same disk.
- 2026-12-30: D7 amended after the second review of the public release: only `offloaded`
  allows the delete, no longer `in_library`. D5 now names the PikPak transfer that the code
  already counted.
- 2026-12-31: D7 amended again: a `completed` or `in_library` torrent of the movie now blocks
  the delete even if another one is `offloaded`.
