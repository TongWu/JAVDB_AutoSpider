# ADR-062: Disposable D1 backup restore rehearsals

**Status:** Accepted (PO constraints accepted in dispatch; implementation pending review)
**Date:** 2026-09-22
**Tracking issue:** [#301](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/301)
**D1 Write Class:** Diagnostic; isolated disposable account only
**Related Implementation Plans:** [IMP-ADR062-01](IMP-ADR062-01-rehearsal.md)
**Translation:** [中文](ADR-062-d1-backup-restore-rehearsal.zh.md)

## Context

D1 is authoritative. Mirror reconciliation and Session rollback do not demonstrate recoverability of backups. The PO accepted disposable-only restores, separate captures and timestamps, explicit skew, versioned evidence, damaged synthetic fixtures, seven-day failed-target retention, and no automatic promotion. This decision implements those constraints without accessing production during development.

## Decision

Internal review found that the initial CLI could provision/import immediately without a separate mutation opt-in. Rehearse and cleanup now default to local-only preview: validate local policy and bundle/receipt, construct no transport, require no credentials, perform no remote calls or mutations, and create/modify no output artifacts. Every target mutation (create, import, delete) requires both `--apply` and `--confirm-account` exactly equal to configured `rehearsal_account_id`; no trimming, case folding, prefix matching or implicit default is permitted. With `--apply`, absent/mismatched confirmation is rejected before transport construction. Confirmation alone still previews. The lifecycle API enforces the equivalent `apply=True, confirm_account=...` gate as defense in depth. Preview is a local plan, never remote identity or restore evidence; all existing ownership and retention gates run again on apply. Source capture remains a separate read/export operation gated by `--allow-source-export`.

Use official Wrangler remote SQL export/import, with REST metadata and read queries for verification. Alternatives considered: reuse pre-existing targets (ambiguous ownership), or validate only in SQLite (does not prove D1 compatibility). Choose freshly created targets in a dedicated non-production Cloudflare account. No restore destination UUID is accepted from an operator. Require an explicit production account/UUID inventory and all three source identities; refuse target accounts overlapping production or sources and refuse returned IDs overlapping source/production IDs. Bind every write to a create receipt plus fresh remote UUID/name/creation-time match. A random run-specific name alone is insufficient. Persist receipts before import; preflight all three destinations before any import.

Credentials are separate explicit environment variables: D1_CAPTURE_TOKEN and D1_REHEARSAL_TOKEN. Never load application config, default Cloudflare credentials, Workers bindings, or SQLite mirrors. Capture credentials are read/export only, rehearsal credentials are scoped to the dedicated account, with no production permission. The operator must verify actual token grants; application code cannot attest provider IAM. Capture and rehearsal are separate commands/processes; no source client is used by rehearsal.

Supported boundary: UTF-8 SQL produced by full `wrangler d1 export --remote`, ordinary tables and indexes, no virtual tables, views, triggers, explicit transactions, attached databases, executable extensions or expression-function execution. Unsupported exports fail closed; never drop production structures to make an export work. Maximum 64 MiB per SQL file, 100,000 projected invariant rows per table, 900 seconds per export/import and 30 seconds per REST request. Source export can block concurrent requests and requires separate operator approval/scheduling. Each of history/reports/operations has capture start/end, source account/UUID and SHA-256. Existing backups require this same version-1 bundle contract; unknown timestamps/provenance are rejected. No Time Travel or raw SQLite input.

An in-memory SQL interpreter computes expected DDL hashes and row counts directly from each SQL artifact, never from a mirror. Only queries against the restored remote D1 supply observed evidence. Verify all supported schema objects and table counts, foreign keys, ReportMovies-to-Session, ReportTorrents-to-Movie, every SessionId-bearing table, legal Session states/WriteMode, and Pending Stage ApplyState and terminal-session residue, and applied pending rows lacking matching committed history (torrent type includes MovieHistoryId, SubtitleIndicator and CensorIndicator). Same Href may legitimately exist in pending and committed history, so overlap alone is not corruption. Legacy history rows with NULL SessionId are counted explicitly as unverifiable. Cross-database relationships are observations at different capture times, not proof of an atomic snapshot. A mismatch fails rehearsal even when skew may explain it; no automatic repair.

The version-1 manifest records source and target identities, capture and restore intervals, capture-start skew and full capture window, expected/observed DDL hashes/counts, named invariant results, failure stage, cleanup due date, and explicit unverifiable checks (cross-database atomicity, IAM scope, full value equivalence, and pre-capture provenance). A successful rehearsal means supported structural/domain checks passed, not bytewise equivalence or permission to promote.

Targets are never automatically deleted on failure. Default retention is seven days for all targets and sensitive local artifacts. Cleanup is a separate command, preview by default; apply only after expiry and a fresh identity/inventory gate for every target. Persist partial creation/import/deletion progress. Operator-owned protected receipts are the cleanup trust root; do not accept untrusted receipts. If creation times out before returning an ID, retain the recorded unique name as an orphan locator and require provider-console reconciliation; never guess/delete by prefix.

Artifacts live outside Git in a new mode-0700 directory with mode-0600 files; no raw rows, tokens or provider error bodies in the manifest/log. Use encrypted local storage, no public CI upload, and delete SQL/receipts/evidence through the documented seven-day retention procedure only after remote cleanup/reconciliation. The CLI does not erase evidence automatically. There is no production restore or promotion command.

## Consequences

Dedicated-account provisioning increases setup cost but makes credential isolation reviewable. Unsupported schemas or budget failures require a new reviewed boundary, not implicit success. All automated development tests use synthetic doubles; remote acceptance remains explicitly unverified until an operator runs the documented rehearsal in an isolated account. No shared API/auth/SQL contract changes require a web-repository follow-up.

## Implementation Roadmap

IMP-ADR062-01 covers policy and evidence, safe D1 transport/lifecycle, CLI and paired operator documentation. Independent review precedes any PR, issue closure or live rehearsal.

## References

- [Cloudflare import/export boundary](https://developers.cloudflare.com/d1/best-practices/import-export-data/)
- [Wrangler D1 commands](https://developers.cloudflare.com/d1/wrangler-commands/)

## Status Log

- 2026-09-19: Number reserved from N03.
- 2026-09-22: Accepted PO constraints translated into the bounded implementation above.
