# API Reference

This page lists the HTTP endpoints exposed by `apps/api`. The authoritative machine-readable schema is [`docs/api/openapi.json`](../../../api/openapi.json); generated TypeScript types in the frontend repo (`javdb-autospider-web`) are derived from it.

For parsing-focused REST usage (page parsing, etc.), see [api-usage-guide.md](api-usage-guide.md).

## Phase 1 Frontend Console Endpoints

These endpoints were added in 2026-05 to support the new web console (`javdb-autospider-web`).

### Discovery

- `GET /api/capabilities` — runtime feature flags + version info. Used by the FE to gate UI per deployment. See [openapi.json](../../../api/openapi.json) for the full shape.

### Configuration

- `GET /api/config` — authenticated configuration view. All sensitive fields are redacted, including credentials, tokens, password hashes, signing keys, and embedded proxy credentials (`PROXY_HTTP`, `PROXY_HTTPS` and `PROXY_POOL`). `include_secrets=false` has the same redacted response. Structured values keep their JSON shape: `PROXY_POOL` entries mask their proxy URLs, and `MEDIA_SERVERS` stays a list in which each `token` reads `********` and any `base_url` userinfo reads `********@`.
- `GET /api/config?include_secrets=true` — admin-only unmasked configuration view; a readonly caller receives `403`.
- `GET /api/config/meta` — authenticated field metadata, including each field's `sensitive` and `readonly` flags.
- `PUT /api/config` — admin-only updates. Submitting the masked placeholder `********` for a sensitive field preserves its stored value rather than overwriting it. In a submitted `MEDIA_SERVERS` list, a `token` of `********` keeps the saved token of the server with the same `instance`, and a masked `base_url` keeps its saved credentials only if the rest of the URL is unchanged. The request fails with `422` when no saved value can be restored, or when two servers share an `instance`.

### Onboarding

- `GET /api/onboarding/status` — returns `{completed, required_missing[], skippable_missing[]}`.
- `POST /api/onboarding/test` — tests one component (`javdb`/`qb`/`proxy`/`smtp`); returns `{component, ok, message, details?}`.
- `POST /api/onboarding/complete` — admin-only; marks setup done.
- `POST /api/onboarding/dismiss-hint` — admin-only; dismisses a Dashboard hint card.

### Generic state

- `GET /api/system/state?key=...` — reads a KV pair from `system_state`.
- `PUT /api/system/state` — admin-only; writes a KV pair.

### Torrent quality

- `GET /api/quality/evaluations?limit=&movie_href=` — authenticated, read-only list of ADR-024 shadow quality evaluations. When `movie_href` is omitted, returns recent evaluations.
- `GET /api/quality/evidence/{info_hash}` — authenticated, read-only torrent-level evidence for the `production_download` role.

The following three endpoints are added by ADR-024 IMP-08 (assist mode, 2026-06-19). They are active only when `TORRENT_QUALITY_POLICY_MODE=assist`; the underlying evaluation rows are populated by the gated assist evaluator.

- `GET /api/quality/recommendations?movie_href=` — authenticated, read-only. Per category, returns the current production choice and the `shadow_rank=1` recommended candidate with a reason-code diff. Response shape: `{items: [{javdb_category, current, recommended, reason_diff}]}`.
- `GET /api/quality/needs-review?limit=` — authenticated, read-only. Returns evaluations where `decision='needs_review'` or `would_replace_current_choice=true`. `limit` defaults to 50, capped at 200; `limit<=0` → 400.
- `POST /api/quality/review-labels` — admin-only. Body: `{info_hash, movie_href, scoring_version, label, note?}` where `label ∈ accept | reject | skip`. Records an operator decision via `TorrentQualityReviewRepo` (the labelled dataset Phase 3 tunes thresholds against). Returns `{status: "recorded"}`. Invalid `label` → 422. `reviewed_at` is stamped server-side; `reviewer` is read from the JWT subject.

### User intent and discovery

These endpoints are dual-backend: the Python FastAPI surface and the
Cloudflare Worker mirror expose the same shapes. UI rendering is gated by
`capabilities.features.watch_intent` and `capabilities.features.subscriptions`.

- `GET /api/subscriptions?active_only=&limit=&offset=` — authenticated list of followed actors (`ActorSubscription`).
- `PUT /api/subscriptions/{actor_href}` — admin-only; follow or reactivate an actor with body `{actor_name?, active}`. The stored key is the normalized `/actors/<id>` href.
- `GET /api/subscriptions/{actor_href}` — authenticated detail for one followed actor.
- `DELETE /api/subscriptions/{actor_href}` — admin-only; unfollow an actor.
- `GET /api/new-works?actor_href=&include_dismissed=&limit=&offset=` — authenticated feed of newly discovered works from followed actors.
- `POST /api/new-works/{video_code}/dismiss` — admin-only; hide a discovered work from the default feed.

### Sessions

- `GET /api/sessions?state=&cursor=&limit=` — cursor-paginated list of ReportSessions.
- `GET /api/sessions/{session_id}` — full session detail incl. writes.
- `POST /api/sessions/{session_id}/rollback` — admin-only; body `{dry_run, include_pending, restore_from_audit}`.
- `POST /api/sessions/{session_id}/commit` — admin-only; body `{force, drop_pending, fanout_claims, emit_metrics}`. `fanout_claims` and `emit_metrics` default to `true` so the HTTP path matches the CLI's full-parity commit (MovieClaim coordinator fanout + `pending_session_verify` JSONL emission); pass `false` to opt into a DB-only commit.

### D1 migrations

Admin-only. Python backend only — the TypeScript Worker does not mirror this surface.

- `GET /api/migrations` — lists `javdb/migrations/d1/*.sql` with applied state, read from the `migration_applied:<id>` keys in `system_state`.
- `POST /api/migrations/{id}/run` — body `{dry_run, acknowledge_unrecorded}`, both defaulting to `true` and `false` respectively.
  - `dry_run=true` returns `{sql_preview, statements}`; `statements` counts executable statements, excluding comments. Never needs `acknowledge_unrecorded` — a preview changes nothing.
  - `dry_run=false` applies the migration to D1 and records it, returning `applied: true`. Also requires `acknowledge_unrecorded: true` for any migration without a ledger marker, which is every migration this endpoint did not itself apply — see `migrations.unrecorded` below.

The runner resolves the target database from the migration's own `wrangler d1 execute javdb-<history|reports|operations>` header line, and **refuses rather than guesses** when that line is absent or names more than one database (`400 migrations.target_db_unresolved`).

Statement boundaries use SQLite's complete-statement rules: a `CREATE TRIGGER ... BEGIN ... END;` definition, including semicolons inside its body, is one executable batch entry rather than multiple partial statements.

Refusals, all raised before any statement runs. The ones that depend only on the file itself — `target_db_unresolved`, `empty`, `not_atomic`, `pragma_unsupported`, `drop_table_unsupported` — are checked *before* `unrecorded`, so a malformed migration reports what is actually wrong instead of teaching operators to set the acknowledgement reflexively:

| Code | Status | Meaning |
| --- | --- | --- |
| `migrations.backend_not_d1` | 409 | `STORAGE_BACKEND` is not `d1`/`dual`. |
| `migrations.already_applied` | 409 | Recorded as applied; replaying a non-idempotent `ALTER TABLE ADD COLUMN` would fail halfway. |
| `migrations.unrecorded` | 409 | The migration has no marker, which means "not applied *through this endpoint*", not "not applied". Resend with `acknowledge_unrecorded: true` once you have checked it against the live schema. |
| `migrations.applied_state_unreadable` | 503 | The ledger could not be read, so "already applied?" is unknown. Fails closed — treating unknown as "not applied" is the dangerous guess. |
| `migrations.target_db_unresolved` | 400 | No unambiguous `wrangler d1 execute javdb-<db>` header. |
| `migrations.unparseable` | 400 | Unterminated string literal — the splitter cannot tell where the statement ends, and would ship a half statement. |
| `migrations.empty` | 400 | No executable statements. |
| `migrations.not_atomic` | 400 | More statements than one D1 batch holds (50), so the script could only be applied in chunks — i.e. non-atomically. Use Wrangler. |
| `migrations.pragma_unsupported` | 400 | The script contains a `PRAGMA`, which is a no-op inside the transaction this runner batches into. `2026_05_13_session_id_to_text_reports.sql` is the shipped example. Use Wrangler. |
| `migrations.drop_table_unsupported` | 400 | The script `DROP`s a table. Inside the batch, foreign keys cannot be relaxed, so any row still referencing it fails the whole batch — the table-rebuild migrations (`2026_05_13_session_id_to_text_*`, `2026_06_16_newworks_composite_pk`) are the shipped examples. Refused categorically, not per reference graph. Use Wrangler. |
| `migrations.claim_failed` | 503 | The ledger entry could not be reserved, so a concurrent apply cannot be ruled out. Nothing ran. |
| `migrations.connection_failed` | 503 | The D1 client could not be opened — missing credentials, typically. Nothing was sent, so the claim is released. |
| `migrations.ledger_absent` | 409 | `system_state` does not exist yet, so nothing can be claimed. Only the migration that creates it may run in that state; apply `0042_system_state_table` first. |

The statements are submitted as **one D1 batch**, which is atomic: they land whole or roll back whole. The ledger entry is claimed with a plain `INSERT` *before* execution — `system_state.key` is the primary key, so two admins racing the same migration are serialized by D1 rather than by a read-then-write window, and the loser gets `already_applied`.

Three failure codes come *after* execution starts, and the first two differ in exactly one respect — whether D1 told us what happened:

- `502 migrations.execution_failed` — **nothing landed**, established rather than assumed. Either no request left the process at all (an open circuit rejects before the POST), or exactly one went out and D1 rejected it, which the atomic batch rolls back whole. The claim is released and the migration lists as unapplied again, so it is safe to retry once the cause is fixed. If the release itself failed, the message says so explicitly — clear the marker before retrying.
- `502 migrations.outcome_unknown` — a request went out and its fate cannot be established: a timeout, a dropped connection, an unclassified error, a batch that returned fewer results than it had statements, **or a rejection that arrived after the transport re-sent the batch**. That last one matters: the transport retries transient failures on its own and a migration batch is not idempotent, so a first attempt that committed and lost its response produces a second attempt rejected with something like `duplicate column name` — a permanent error describing the retry, not the migration. The two 502s are told apart by the port's sent-request counter, not by the exception type. D1 may have committed the batch and lost the response on the way back, so this is **not** a rollback. The claim is deliberately **kept**, which makes the migration read as applied and blocks an accidental replay. Check the live schema: if the change landed, leave the marker; if it did not, clear it and re-run.
- `500 migrations.record_failed` — only reachable for the bootstrap migration that CREATEs `system_state` itself, which has no ledger to claim against beforehand and is therefore recorded afterwards. The schema change already landed: **do not re-run it**, record it manually instead.

> **`applied` means "applied through this endpoint", not "present in D1".** The `migration_applied:` keys are only ever written here, so a migration run with `wrangler d1 execute` — which is how every historical migration was applied — still lists as unapplied. That is why `acknowledge_unrecorded` is demanded **per migration** rather than only while the ledger is empty: gating on an empty ledger would protect exactly one request, and the moment the first API apply wrote a marker every remaining wrangler-applied file would lose the speed bump while still listing as unapplied. Several of those files are destructive — the `2026_05_13_session_id_to_text_*` set rebuilds tables from a hardcoded column list and `DROP`s the originals, so replaying one today would discard every column added since. Unrecorded means unknown, and unknown is answered by a human, once, per file.

### Diagnostics — site-contract drift (ADR-035)

Read-only surface over the site-contract drift sentinel. Gated by `capabilities.features.site_drift_sentinel` (the frontend hides the drift panel when it is `false`).

- `GET /api/diag/ops-incidents?incident_type=site_drift` — filter persisted ops incidents by type; `incident_type=site_drift` returns drift incidents specifically (also accepts `status`, `run_id`, `session_id`, `confidence`, `limit`).
- `GET /api/diag/parse-field-health` — latest committed per-field parse health. Response:

  ```json
  { "items": [ { "page_type": "index", "field": "href", "severity": "critical",
                 "fill_rate": 0.99, "sample_count": 120, "observed_at": "...",
                 "baseline": null, "threshold": 0.99, "status": "ok" } ] }
  ```

  `status ∈ ok | critical_drift | soft_drift | no_baseline | insufficient_sample`.

### Test mode (E2E only)

- `POST /api/test/reset` — present only when the server is started with `TEST_MODE=1`. Truncates ops/history tables. **Must never be enabled in production.**
- `POST /api/test/seed-sessions` — present only when the server is started with `TEST_MODE=1`. Idempotently seeds three deterministic sessions (`test-committed-001`, `test-finalizing-002`, `test-inprogress-003`) covering committed/audit, finalizing/pending, and in_progress/audit lifecycles so real-data E2E rollback specs have predictable fixtures. Response: `{seeded, session_ids}`.


## Consumer configuration evidence (ADR-061)

Admins can read `GET /api/config/consumers` for current observations and
`GET /api/config/job-snapshots/{job_id}` for retained job-start evidence.
Both return `schema_version: 1` and three consumer entries: `api_process`,
`cli_accessor`, `launched_job`. Historical responses also include `job_id`.
Each entry contains `status`, `reason`, `snapshot`, and `digest`.

- `observed`: current, unpersisted observation; never proof of a historical job.
- `captured`: immutable evidence acknowledged by Operations D1.
- `unobservable`: this process cannot measure the consumer (for example a
  Cloudflare dispatch cannot measure a GitHub runner).
- `snapshot_unavailable`: capture/read failed, writes were forbidden, or no
  retained evidence exists; `snapshot` and `digest` are null.

Python local API evidence uses the same resolver as runtime: override store > its
imported config module > defaults, with derived legacy qB URL identified separately.
Python GitHub dispatch instead records only the actual identity inputs: the token
from `cfg('GIT_PASSWORD')` and the repository from parsed `cfg('GIT_REPO_URL')`,
falling back to environment `GH_ACTIONS_REPO`. One immutable resolution supplies
both evidence and the client; saved API overrides do not supply this dispatch.
These fields contain presence/source metadata only, never token or repository strings.
CLI evidence records actual `cfg()` calls, including distinct caller defaults;
it does not infer consumption from a saved API config. An API-launched child
reads saved overrides through `cfg()` itself, so those calls report
`override_store`. Launched-job evidence is
limited to resolved launch options. Direct imports, later dynamic reads and
external consumers remain unobservable. `source` is one of `default`,
`config_module`, `override_store`, `derived`, `launch_options`, `environment`, `unknown`.

Only reviewed booleans, safe integers and finite enums include `value`. Secrets,
URLs, proxy/JSON structures, free text, fractional numbers and unknown fields
include safe `present`/`source` metadata only. A digest is SHA-256 of canonical
redacted JSON including its observation timestamp and consumer. It proves
neither secret identity nor equality; use field observations to compare runs.
The UI presents current evidence and historical lookup in Settings → Configuration
for admins only. Live current observations are not persisted by reading them.

### Migration, retention and failure handling

Before deploying either backend, apply
`javdb/migrations/d1/2026_09_22_add_config_snapshots.sql` to **Operations D1** using
your established D1 migration procedure. The paired Web repository carries the
byte-identical SQL at `server/contracts/config_snapshots.sql`. This is a
`diagnostic` write surface, independent of Session/Pending history. SQLite is
never a production snapshot fallback. No automatic runtime table creation is used.

Records are keyed by `(job_id, consumer)`, inserted once and reject UPDATE.
Diagnostic reads/writes observe an existing shared Operations breaker and fail
immediately when it is not CLOSED; they never create, probe, rearm, trip or heal
the breaker or change its counters. Ordinary D1 clients retain normal recovery.
Only duplicates with identical canonical redacted payload and digest (including
timestamp) return `captured`; mismatches return `snapshot_unavailable` with null
payload/digest and a sanitized alert, while historical reads retain the original
evidence. No replay refreshes expiry. Reads hide
records at the exact 90-day boundary. Worker cron runs daily at 03:17 UTC;
`StaleSessionCleanup.yml` also cleans expired records on scheduled runs or manual
apply runs scoped to `all`/`operations`; manual `history`/`reports` runs keep snapshot
cleanup in dry-run mode.
Operator cleanup is dry-run by default, with a fixed retention interval:

```bash
python3 -m apps.cli.db.cleanup_config_snapshots
python3 -m apps.cli.db.cleanup_config_snapshots --apply
```

API launches pass `JAVDB_CONFIG_SNAPSHOT_JOB_ID` to spider/pipeline; the child
consumes and removes it, preventing inheritance by later nested jobs. That child
records only `cli_accessor` and `launched_job`, because the API parent owns
`api_process` for the job ID. Standalone CLI runs generate a `cli-...` ID, log
`CONFIG_SNAPSHOT_JOB_ID=...`, and record `api_process` as `unobservable`. CLI start
capture writes its consumers in one bounded Operations-D1 batch. Worker
dispatch evidence belongs to its dispatch job ID; a remote runner has its own
CLI ID and is not falsely linked to parent consumption evidence.

D1 absence or an unexpected capture failure does not fail the job. The status is
`snapshot_unavailable`, with a constant sanitized ERROR alert (and a GitHub Actions
error annotation). Python appends a sanitized diagnostic event to
`reports/D1/config_snapshot_events.jsonl`; it is not canonical evidence. Local job
metadata also records the API capture status. No raw exception or config payload
is included in snapshot alerts. `JAVDB_FORBID_DB_WRITES` is an expected zero-write
mode: capture returns `snapshot_unavailable` / `writes_forbidden` before constructing
D1 and emits neither an ERROR/annotation nor a diagnostic file.

### Launch receipts and validation

Python local launch routes are `POST /api/tasks/daily`, `/api/tasks/adhoc`, and `/api/jobs/spider`; generic remote dispatch is `POST /api/gh-actions/runs`. Worker also launches jobs from `/api/ops/qb/filter-small`, `/api/ops/rclone/run`, `/api/ops/cleanup/stale-sessions`, `/api/sessions/{session_id}/rollback`, and `/api/onboarding/test` (`qb`/`proxy`). Python operations, rollback and onboarding probes run inline and therefore have no remote receipt. Every job launch allocates `job_id` and captures before starting work; its response includes `config_snapshot_status` (`captured` or `snapshot_unavailable`). Worker onboarding also preserves its existing nested `details.job_id`. Local completion metadata retains the original capture status.

Worker GitHub dispatch and snapshots share the exact environment resolver for `GH_ACTIONS_TIER`, `GH_ACTIONS_TOKEN`, and `GH_ACTIONS_REPO`; these fields have source `environment`, and only presence metadata is exposed. Conflicting saved D1/default values do not override environment bindings. Python generic remote dispatch uses one bounded shared Operations-D1 batch for the three independent consumer insert/readback pairs and always closes it; a consumer readback conflict degrades only that consumer. It validates the GitHub token and repository before capturing, so a `503 gh_actions.config_missing` response leaves no snapshot rows. Remote CLI and runner rows are explicitly persisted as unobservable, without claiming runner-side consumption.

Reasons are restricted to `not_observed_in_this_process`, `capture_failed`, `writes_forbidden`, `observation_failed`, `no_retained_evidence`, `storage_unavailable`, and `invalid_evidence`. SQL enforces null reason for captured records and the fixed unobservable reason for null-payload records. The migration is unreleased and must be applied before deployment; it does not retrofit an earlier development table created with `IF NOT EXISTS`. For disposable local development databases, recreate the test table with this migration; do not drop production evidence. Reads reject invalid status/reason/payload/digest combinations without echoing row text, and drop an unknown persisted consumer instead of reclassifying it. The UI rejects unknown reason text and announces successful refresh/lookup through localized polite live status.

Generic workflow inputs may contain credentials; they are dispatched to GitHub but are not copied into the new generic job tracking row or configuration evidence.

Python diagnostic connections fail immediately if the shared D1 breaker is not
CLOSED, without waiting for or probing recovery; ordinary storage clients retain
their existing recovery behavior. HTTP attempts keep a three-second transport
timeout and no retries (not a universal DNS/filesystem wall-clock deadline).
Historical snapshot reads and the complete local launch handlers
(`POST /api/tasks/daily`, `/api/tasks/adhoc`, and `/api/jobs/spider`) run in the
FastAPI worker thread pool so synchronous capture/launch I/O does not stall other requests
on the event loop. Capture still finishes before the subprocess or job thread starts.
