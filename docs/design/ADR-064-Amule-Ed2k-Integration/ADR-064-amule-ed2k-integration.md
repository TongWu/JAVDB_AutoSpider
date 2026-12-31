# ADR-064: aMule Integration for ed2k Links

**Status:** Accepted
**Date:** 2026-12-24
**Author:** Ted
**Related Implementation Plans:** none (small enough to ship with this ADR)
**D1 Write Class:** additive <!-- new rows in the existing PikpakHistory table; no schema change -->

## Context

JavDB lists some LTX releases only as `ed2k://` links. PikPak offline download
took one of four such links on 2026-12-24 (START-292). SNIS-170, SNIS-208 and
SNIS-188 failed with "Task connection timeout". Missing sources is the likely
cause, but it is not proven.

The operator runs aMule 3.2.0 on a home NAS. A real ed2k client can wait days
for sources. Whether it finds any for these files is not known yet.

## Decision

Send ed2k links to aMule through **amuleapi**, the REST daemon that ships with
aMule 3.1+, over HTTPS.

### Approaches Considered

| Approach | Why not chosen |
| --- | --- |
| **amuleapi (REST)**, chosen | n/a. Official, JSON, needs only `requests` |
| Own EC client (port 4712) | aMule's development branch (3.3.0) replaces the EC login with SRP and drops the old one, so the client would break on upgrade |
| `amulecmd` | Has to be installed on every runner, at a version that matches the daemon, and its text output parsed |
| amuleweb (port 4711) | Plain HTTP with HTML pages only |

### Design Decisions

D1. **The control port is never exposed directly.** Up to aMule 3.0, EC traffic
is not encrypted after a salted-hash login. From 3.1 encryption exists but is not
required by default. aMule 3.2.0 fixes a crash that anyone who can reach the EC
port could trigger without a password. amuleapi has no TLS of its own, so it sits
behind an HTTPS proxy. `AMULE_API_URL` must be `https://` (`http://` only for
localhost), and redirects are not followed.

D2. **aMule first.** For ed2k links aMule is the first choice and PikPak the
second. PikPak may take over a link that aMule refused (`rejected`) or that has
stalled. The caller decides; this integration only reports.

D3. **State reuses `PikpakHistory`.** Rows are keyed by the lower-case ed2k hash
with statuses `amule_submitted`, `amule_success` and `amule_failed`:

- `TorrentName` holds the video code, `MagnetUri` the ed2k link, `Category` is
  `aMule`, and `DateTimeAddedToQb` is the submission time.
- `DateTimeUploadedToPikpak` stays empty, so the PikPak trend chart is unchanged.
- The ownership ledger reads only `success`, so an aMule file is never counted as
  a PikPak copy.

D4. **One submission per hash.** A link is not sent when its newest row is
`amule_submitted`, `amule_success`, `submitted` or `success`, or when aMule
already has the file. If the history cannot be read, nothing is sent. Two callers at
the same moment can both send it; aMule then keeps one download, because it accepts
a link that is already queued without adding it again.

D5. **Finished means aMule says so**: `completed` in the queue, or a shared file
that is not `incomplete`. A submitted file that aMule no longer lists is shown as
`missing` and is not sent again.

D6. **Stalled** means 14 days without received data. It is only reported, and not
set when aMule gives no timestamp.

D7. **Nothing is deleted or moved.** The client has no delete, pause or
preference call. Finished files stay in the folder of their aMule category (D9).

`status` lists only this project's downloads unless `--all` is given, because the
names of other downloads would end up in the Actions log.

D8. **Kept apart from torrents.** No qBittorrent call, no `TorrentHistory`,
`AcquisitionOutcome` or `DedupRecords` row, so an ed2k submission can never
release a GDrive folder for deletion.

D9. **Own category in aMule.** Links go into the aMule category `JavDB LTX`, found
by name at each submission. The operator creates it and picks its folder; the
client never creates one. Without it, links go into the default category. When the
category list cannot be read, the link is not sent (`failed`).

## Consequences

### Positive

- No new dependency and no D1 migration.
- The same code runs on GitHub-hosted and self-hosted runners.

### Negative

- The PikPak queue page and its total count include aMule rows.
- `amule_success` is only recorded while aMule still lists the file. A file moved
  out of the shared folders before a `--save` run stays `amule_submitted`.
- amuleapi locks out an address after 5 failed logins. Behind a proxy all callers
  may share one address, so a stranger could lock this project out for 5 minutes.
  Cloudflare Access would prevent that; it is not supported here yet.

## Implementation Roadmap

| Phase | Ships | Deferred |
| --- | --- | --- |
| 1 (this ADR) | `submit_ed2k()`, `apps.cli.amule.submit`, `apps.cli.amule.status`, manual workflow `AmuleLink.yml` | n/a |
| 2 ([ADR-066](../ADR-066-LTX-Ed2k-Queue/ADR-066-ltx-ed2k-queue.md)) | The daily run calls `submit_ed2k()` when `LTX_ED2K_ENABLED` is on, with PikPak as fallback. `status --save` appends `amule_success` only if the newest row is still `amule_submitted`, in one statement | Switching it on; the conditions are under "Before switching it on" in ADR-066 |

## References

- [aMule 3.2.0 changelog](https://github.com/amule-org/amule/blob/3.2.0/docs/CHANGELOG.md)
- [amuleapi REST reference](https://github.com/amule-org/amule/blob/3.2.0/docs/api/REFERENCE.md)
- [amuleapi quick start](https://github.com/amule-org/amule/blob/3.2.0/docs/QUICKSTART-AMULEAPI.md)

## Status Log

- 2026-12-24: Accepted. `health` and `version` answered over HTTPS (aMule 3.2.0).
  No link has been submitted yet.
- 2026-12-26: Added D9.
