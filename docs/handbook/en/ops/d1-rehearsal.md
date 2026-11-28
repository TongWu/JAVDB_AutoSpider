# Disposable D1 backup restore rehearsals

This manual exercise checks whether three D1 SQL backups restore into newly created, isolated D1 databases. It never promotes a target or restores into an existing database. D1 remains authoritative; SQLite mirrors are never read. See [ADR-062](../../../design/ADR-062-D1-Backup-Restore-Rehearsal/ADR-062-d1-backup-restore-rehearsal.md).

## Prerequisites and authority

1. Complete independent review and run the synthetic tests first:

   ```sh
   python3 -m pytest tests/unit/test_d1_rehearsal.py -q
   python3 -m apps.cli.db.rehearsal --help
   ```

2. Provision a dedicated Cloudflare account for disposable data. It must differ from the source account and every production account. Do not deploy applications, bindings or scheduled writers there. Only the rehearsal operator may write there while a rehearsal is running.
3. Inventory **all** production account IDs and database UUIDs in an operator-owned policy file, and confirm the three source identities. Omission invalidates the safety claim; the CLI cannot discover an omitted production account. Protect policy, backup bundles and manifests from modification by other users.
4. Obtain two distinct credentials from your secret manager. `D1_CAPTURE_TOKEN` is source-account read/export only; `D1_REHEARSAL_TOKEN` has D1 create/read/import/delete permission only in the dedicated account. Verify provider IAM grants independently. Never grant the target token production access. Do not place token values in commands, policy, Git or reports. Prefer separate shell processes with only the required token present; capture and confirmed apply reject identical tokens if both are set; preview does not inspect credentials. Default `CLOUDFLARE_API_TOKEN`, config.py and Wrangler login are not used.
5. For capture or confirmed apply, install an operator-reviewed Wrangler 4 executable, accessible as `wrangler` or supplied with `--wrangler /absolute/path/to/wrangler`. The CLI does not install or update Wrangler. The API uses explicit account URLs; Wrangler runs with a generated config, isolated home/cwd and explicit token.
6. Use an encrypted local volume outside Git for artifacts. Capture/apply output directories must be new with an existing parent; local preview does not create them; the CLI creates them as 0700 and files as 0600. Never upload SQL or manifests to public CI artifacts.

Example policy (`/secure/d1/policy.json`; replace every identity with your verified inventory):

```json
{
  "version": 1,
  "production_inventory_complete": true,
  "production_accounts": ["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
  "production_database_ids": [
    "00000000-0000-0000-0000-000000000001",
    "00000000-0000-0000-0000-000000000002",
    "00000000-0000-0000-0000-000000000003"
  ],
  "source_account_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "sources": {
    "history": "00000000-0000-0000-0000-000000000001",
    "reports": "00000000-0000-0000-0000-000000000002",
    "operations": "00000000-0000-0000-0000-000000000003"
  },
  "rehearsal_account_id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
}
```

The source can be an already isolated D1 copy. Source UUIDs are also denied as targets, even when they are absent from the production list. Policy version 1 requires one account holding three distinct source databases. There is no target-UUID override.

## Supported backup boundary

The bundle consists of `bundle.json` and exactly named `history.sql`, `reports.sql`, `operations.sql`. Input is a full UTF-8 [Wrangler remote SQL export](https://developers.cloudflare.com/d1/best-practices/import-export-data/), with ordinary tables and indexes. Unsupported SQL fails closed: virtual tables, views, triggers, explicit transactions, ATTACH/DETACH, extension/function execution and pragmas other than `defer_foreign_keys`. SQL requiring expression functions is outside this initial boundary. Do not change production schemas to bypass these restrictions. Raw SQLite files, mirror dumps, Time Travel restores and partial/table-only exports are not supported.

Budgets: 64 MiB per SQL artifact, 100,000 rows per table's invariant projection, 30 seconds per REST request/local SQL interpretation, 900 seconds per Wrangler operation. These are per-operation limits, not an atomic transaction or a total-run SLA. Provider limits can be lower. Exceeding a budget fails the rehearsal and retains any allocated targets. No retry silently creates another target.

For existing real backups, use their original export files with a version-1 `bundle.json` containing `status: "captured"` and a `databases` object keyed by all three logical names. Each entry must contain:

| Field | Meaning |
| --- | --- |
| `source_account_id`, `source_database_id` | Original D1 identity, matching policy |
| `capture_started_at`, `capture_finished_at` | Known timezone-bearing ISO timestamps for this export, end ≥ start and not in the future |
| `sql_sha256` | Lowercase SHA-256 of the exact UTF-8 file bytes |

Do not invent missing provenance or timestamps. Reject incomplete/failed captures. Existing-backup metadata is operator attestation, not cryptographic proof of what the source contained. The manifest explicitly marks pre-capture provenance unverifiable.

## Separate capture

Capturing a source is a read/export operation but may lock D1 requests. Schedule a window and obtain explicit source-access approval before running this command. Development/testing of this feature does not authorize production capture. With only `D1_CAPTURE_TOKEN` injected by your secret manager:

```sh
python3 -m apps.cli.db.rehearsal capture \
  --policy /secure/d1/policy.json \
  --output /secure/d1/capture-20260922 \
  --allow-source-export
```

The tool verifies each source UUID and runs `wrangler d1 export DB --remote` with an explicit generated binding. Each database is captured separately, with its own start/end time and hash. A failed export leaves a failed bundle and partial artifacts for diagnosis; it is not eligible for rehearsal. No source writes, schema alterations or cross-database snapshot claims are made.

## Rehearse a captured bundle

Rehearsal defaults to local-only preview. No credential or installed Wrangler is required for preview; no transport is constructed, no remote call is made, and no output directory or artifact is created. It validates local policy, bundle hashes/intervals and backup invariants, and displays the configured account and diagnostic counts. Preview does not prove target ownership or a successful remote restore:

```sh
python3 -m apps.cli.db.rehearsal rehearse \
  --policy /secure/d1/policy.json \
  --bundle /secure/d1/capture-20260922 \
  --output /secure/d1/run-20260922
```

To permit target creation/import, use both flags below in a separate process with only `D1_REHEARSAL_TOKEN` injected. Replace the example account with the exact `rehearsal_account_id` in your reviewed policy:

```sh
python3 -m apps.cli.db.rehearsal rehearse \
  --policy /secure/d1/policy.json \
  --bundle /secure/d1/capture-20260922 \
  --output /secure/d1/run-20260922 \
  --apply --confirm-account bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
```

With `--apply`, missing `--confirm-account` or any account mismatch (including case or whitespace) exits 2 before constructing a transport. The account must match exactly: no normalization or implicit default. `--confirm-account` alone remains preview. These same rules apply to cleanup deletion. The lifecycle API also requires `apply=True, confirm_account=...` for mutation; existing account/ownership/retention checks remain mandatory.

All three artifacts are parsed before any remote creation. Expectations come from a new in-memory interpreter of the SQL artifact, never a local mirror. The service creates uniquely named targets, records create receipts immediately, and checks fresh provider UUID/name/creation time against those receipts. Target and source/production account/ID collisions are rejected. All three destinations are checked before the first import, and each is checked again immediately before its import.

Observed DDL hashes/counts and domain checks come from remote D1 queries after import. No `--local` fallback exists. Failed imports, query failures, unexpected schema or count differences and damaged relationships yield exit 1 and `status: failed`. Preflight/CLI rejection yields exit 2. Preview exits 0 when local input checks pass (1 for failed backup invariants), but cannot claim a remote rehearsal passed. For confirmed apply, exit 0 means the supported checks passed; it does not authorize promotion or prove full value equivalence.

## Evidence and interpretation

`manifest.json` is version 1. It records a random `run_id`, per-database source metadata and target create receipts, capture/restore timestamps, exact SQL hash, expected/observed schema-object hashes and row counts, named checks, stage/error type on failure, and `cleanup_after`. `backup_checks` records artifact-derived diagnostics separately from restored-D1 `checks`, so an import rejected by D1 still retains specific backup defects; local checks never count as remote proof. Row projections and raw DDL, SQL, tokens and provider error bodies are not included. SQL files remain sensitive even though the manifest excludes data rows.

`capture_start_skew_seconds` is latest minus earliest export start. `capture_window_seconds` spans earliest start to latest finish. `cross_database_atomic` is always false. Cross-database Session checks are observations subject to skew; a failed relationship remains failed even if skew might explain it. Inspect the source capture windows rather than automatically repairing data.

Checks cover required tables/columns, foreign keys, ReportMovies → ReportSessions, ReportTorrents → ReportMovies, TorrentHistory → MovieHistory, every SessionId-bearing table, legal Session status/WriteMode, Pending Stage ApplyState, terminal Session residue and applied pending rows lacking matching history (torrent type uses MovieHistoryId + SubtitleIndicator + CensorIndicator). Pending rows and committed history can legitimately share Href. A non-null orphan SessionId fails; nullable legacy SessionIds are counted as `unverifiable` where the domain permits them.

Explicit unverifiable items include cross-database atomicity, provider credential scope, complete row-value equality and pre-capture provenance. Reserved `sqlite_*` and `_cf_*` objects are excluded from schema/count evidence. DDL/count equality cannot detect every changed value. This is a structural/domain rehearsal, not a complete content audit. Synthetic tests verify logic only; they are not evidence of a successful remote D1 rehearsal. Save the remote manifest only after a separately authorized isolated run.

## Seven-day cleanup and sensitive artifact retention

Successful and failed targets remain for seven days by default; completed runs set expiry seven days after completion. Interrupted runs retain the initial seven-day date and their durable partial receipts. Run cleanup daily from a trusted operator environment; no production workflow or automatic scheduler is installed by this feature.

Cleanup preview is local-only and allowed before expiry: it reads the protected receipt without constructing a transport or checking live ownership, needs no credentials, and never rewrites the receipt:

```sh
python3 -m apps.cli.db.rehearsal cleanup \
  --policy /secure/d1/policy.json \
  --manifest /secure/d1/run-20260922/manifest.json
```

After `cleanup_after`, deletion requires both `--apply` and an exact account confirmation; only this confirmed path constructs a transport and proves target ownership remotely:

```sh
python3 -m apps.cli.db.rehearsal cleanup \
  --policy /secure/d1/policy.json \
  --manifest /secure/d1/run-20260922/manifest.json \
  --apply --confirm-account bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
```

Confirmed cleanup apply trusts only your protected local receipt plus fresh provider identity; do not pass downloaded or modified receipts. It verifies every known target before deleting any, rechecks each before deletion, and records each successful deletion immediately. A changed/missing identity blocks deletion. On partial failure, rerun the same command after investigation; already acknowledged deletions are skipped. If a delete succeeded but its acknowledgment was lost, reconcile manually in the dedicated account: the tool does not assume an absent target was safely deleted.

A create timeout may leave a target with an unknown UUID. `requested_name` and `creation_attempted_at` identify that unresolved attempt; cleanup returns `unresolved` (exit 1) until you reconcile it through the provider console. Never delete by prefix, never treat a missing receipt as ownership proof, and never edit a receipt to substitute a different target.

SQL artifacts, bundles, receipts and manifests have the same default seven-day sensitive-data retention. After remote cleanup reports `deleted`, and any unknown creation attempts are reconciled, remove the exact local SQL/bundle/evidence files using your encrypted-volume retention procedure. The tool intentionally does not erase diagnostic artifacts itself. A failed capture without targets still requires manual local artifact deletion after seven days. Do not use a recursive wildcard over a shared backup directory. If diagnosis needs longer retention, the operator must record an explicit exception and arrange a new deletion date.

## Related procedures

- [Session rollback](d1-rollback.md) handles pipeline lifecycle recovery, not backup rehearsal.
- [ADR-062](../../../design/ADR-062-D1-Backup-Restore-Rehearsal/ADR-062-d1-backup-restore-rehearsal.md) defines the boundary and implementation plan.
