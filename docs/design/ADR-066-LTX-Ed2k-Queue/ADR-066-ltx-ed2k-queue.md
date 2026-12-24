# ADR-066: Queue LTX Releases That Exist Only as ed2k Links

**Status:** Accepted
**Date:** 2026-12-25
**Author:** Ted
**Related Implementation Plans:** none (small enough to ship with this ADR)
**D1 Write Class:** additive <!-- new rows in the existing PikpakHistory table; no schema change -->

## Context

Some movies have an LTX release (AI-regenerated 无码破解) only as an `ed2k://` row
on JavDB. qBittorrent rejects ed2k links, so both parsers dropped these rows and
the release was never downloaded.

What was measured on 2026-12-24:

- JavDB puts the real link in the page only for a logged-in visitor. Anyone else
  gets `/login` as the link; the name, size and tags are still shown.
- PikPak offline download took one of four links (START-292, done in about 2 s).
  SNIS-170, SNIS-208 and SNIS-188 failed with "Task connection timeout, unable to
  be added". Missing sources is the likely cause, but it is not proven.

## Decision

The spider queues such a link in `PikpakHistory`. A separate, later step submits
the queue. The whole path is off unless `LTX_ED2K_ENABLED` is set.

### Approaches Considered

| Approach | Why not chosen |
| --- | --- |
| **Queue in `PikpakHistory`, submit in its own step**, chosen | n/a |
| Submit inside the bridge run | The bridge stops when qBittorrent is down and returns early when it has no old torrents; ed2k needs neither |
| A new table | A D1 migration for columns `PikpakHistory` already has |
| Collect names first, refetch the page logged in later | Needed only while detail pages were anonymous; superseded by sharing the login session with the detail workers |

### Design Decisions

D1. **ed2k rows stay apart from magnets.** Both parsers put them in
`MovieDetail.ed2k_links`. `magnets` is unchanged, so nothing that feeds
qBittorrent, `TorrentHistory` or the report CSV can see an ed2k link.

D2. **Selection.** A link is taken only when the movie has no LTX magnet. The name
must be LTX, the link a complete ed2k file link, and the file not a subtitle file.
Of several, the order is: 字幕 tag, resolution, size.

D3. **No link, no row.** A `/login` row is dropped by the parser. The movie gets
another chance when the spider next fetches its page.

D4. **State is `PikpakHistory`,** keyed by the lower-case ed2k hash, with category
`LTX ed2k` and the video code as `TorrentName`:
`queued` → `submitted` → `success` / `failed`. `DateTimeAddedToQb` holds the time
the row was written. The statuses `amule_submitted`, `amule_success` and
`amule_failed` are written by the aMule integration ([ADR-064](../ADR-064-Amule-Ed2k-Integration/ADR-064-amule-ed2k-integration.md)).

D5. **One link per movie.** A link is not queued when its hash is known, or when
another ed2k link of the same movie is waiting, running or done. When a new link is
queued after an earlier one failed, the earlier one is no longer retried.

D6. **Submission: aMule first, PikPak second.** At most 20 links per run, oldest
first. If the history cannot be read, nothing is sent. PikPak saves into
`{PIKPAK_ROOT_FOLDER}/LTX ed2k` and takes a link only when:

- aMule rejects it (same run), or
- aMule has received no data for it for 14 days. aMule keeps its own download, so
  the file can arrive twice.

A link that aMule fails on stays queued for the next run; after three such failures
in a row aMule gets no more links in that run. A link PikPak has tried never goes
back to aMule. A link that was only sent by hand with `apps.cli.amule.submit`, and never queued
by the spider, does not go to PikPak. Without `AMULE_API_URL` and `AMULE_API_PASSWORD`, all links go to PikPak.

D7. **PikPak retry.** A link gets 3 tries, at least 7 days apart. A task that PikPak
still runs after 7 days, or no longer lists, counts as failed. Two cases differ:

- A full drive writes no row, so the link stays queued and no try is used. Three
  such answers in a row stop the batch.
- "File deleted" is never retried, the same rule the bridge has for torrents.
  Whoever deleted the file would otherwise get it again.

D8. **The bridge ignores ed2k rows.** It would otherwise look their hashes up in
qBittorrent.

D9. **No GDrive deletion.** An ed2k submission writes no `DedupRecords` and no
`AcquisitionOutcome` row, so it can neither queue nor release a folder.

## Consequences

### Positive

- LTX releases without a magnet become reachable, without a D1 migration.
- A failure in this path never affects the magnet result of the same movie.

### Negative

- It works only on pages fetched while logged in. Pages that went through the
  Cloudflare bypass service are anonymous and yield no link.
- While aMule is unreachable, queued links wait; PikPak does not step in.
- A link that aMule no longer lists (finished and moved away, or cancelled) stays
  `amule_submitted` and is not sent again.
- If the row for an accepted PikPak task cannot be written, the step exits 1, and the
  link may be sent again on the next run.
- Two runs at the same time (manual and scheduled, on D1) can both send a link to
  PikPak. aMule refuses the second one.
- If PikPak does not return the ID of the `LTX ed2k` folder, the file goes to the
  account root, as with torrents.
- The file keeps the name in the link. Renaming on PikPak was not tried.
- The step does not show up in the pipeline email. Its log is `logs/ltx_ed2k.log`.

## Implementation Roadmap

| Phase | Ships | Deferred |
| --- | --- | --- |
| 1 (this ADR) | Parsing, selection, queue, submission to aMule and PikPak, switch (off) | n/a |

**Before switching it on:**

1. aMule has downloaded one real link.
2. The login session is shared with the detail workers.
3. START-292 is recorded in `PikpakHistory` as `success`. It is already on PikPak
   from the test and would be submitted again.

## References

- [ADR-064](../ADR-064-Amule-Ed2k-Integration/ADR-064-amule-ed2k-integration.md): aMule Integration for ed2k Links
- [BFR-051](../BFR-051-JavDB-Redesign-Silent-Zero-Output/BFR-051-javdb-redesign-silent-zero-output.md)

## Status Log

- 2026-12-25: Accepted. Implemented, switched off. Tested with fake aMule and
  PikPak clients only; the four links above were submitted by hand, before this code existed.
