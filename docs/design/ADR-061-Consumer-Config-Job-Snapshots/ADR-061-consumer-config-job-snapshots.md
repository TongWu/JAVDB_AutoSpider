# ADR-061: consumer provenance and immutable redacted job snapshots

**Status:** Accepted — implemented in [#318](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/318) with [Web #55](https://github.com/TongWu/JAVDB_AutoSpider_Web/pull/55); production Operations D1 migration pending
**Date:** 2026-09-22
**Tracking issue:** [#300](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/300)
**D1 Write Class:** Diagnostic (ADR-042), synchronous acknowledgement, no queued-write success
**Related Implementation Plans:** [IMP-ADR061-01](IMP-ADR061-01-config-snapshots.md)
**Translation:** [中文](ADR-061-consumer-config-job-snapshots.zh.md)

## Context

A saved configuration is not proof of what a process consumed. The Python API merges defaults, its imported config module and a sparse override store, while central CLI `cfg()` reads its own imported module and caller defaults. Cloudflare dispatches GitHub Actions without observing the runner. Existing merged-config views and BFR-044 propagation fixes do not provide historical consumer evidence.

## Decision

Capture independent, version-1 redacted consumer records at job start. Operations D1 is the only canonical store, including in SQLite deployments; absent D1 credentials produce unavailable evidence. Capture is diagnostic and must never change job success, pending history or Session rollback semantics. Records use `(job_id, consumer)` identity, insert-only writes and a database UPDATE rejection trigger. Delete records only after 90 days; do not refresh expiry on retries. A job ID identifies a launch, not a Session. Standalone CLI launches generate an independent ID; API launches pass only that ID through the environment. Nested jobs use independent IDs.

Consumers are `api_process`, `cli_accessor`, and `launched_job`. The API records values from the same resolver as its runtime, with sources `default`, `config_module`, `override_store`, or `derived`. The central accessor records actual calls with the caller's fallback and source, immediately redacted; multiple callers with different defaults remain distinct observations. Its scope is explicitly partial: direct imports and later reads are unobservable. Spider/pipeline start hooks capture these observations after startup imports and parsed launch arguments independently of API observations. Launched-job fields describe observed launch arguments only; uninstrumented runtime/plugin consumers and future dynamic coordinator overrides are explicitly unobservable. No parent-side inference can claim a child consumed the API value. Worker records combine its request-time D1/default configuration view with the actual environment binding resolution used by dispatch; Python CLI and remote runner are explicitly unobservable at dispatch. Runner-side start hooks create their own evidence, not retroactive dispatch proof.

Redaction belongs to a pure core serializer, with an equivalent Worker implementation and shared golden fixture. Persist only reviewed boolean/numeric fields and validated finite enum values. All credentials (including usernames, tokens, cookies, URLs, proxy dictionaries, arbitrary JSON and free-form strings) and unknown keys carry safe presence/source metadata only; no masked suffixes, lengths, paths, raw error text, secret hashes or reusable fingerprints. Explicit sensitive metadata and key-name detection override the allowlist. This conservative policy deliberately redacts some non-secret free-form fields. Sources and consumer/reason identifiers are fixed enums, never user input. Reject non-finite numbers. Digest SHA-256 covers a canonical JSON redacted representation (sorted ASCII keys, compact JSON, safe integer/boolean/string values); it is not secret identity/equality evidence. Timestamp and consumer identity are included, digest and persistence status are not. Snapshot mutations after capture cannot change persisted history.

`GET /api/config/consumers` returns `{schema_version: 1, consumers: [...]}` with independent live observations. `GET /api/config/job-snapshots/{job_id}` returns `{schema_version: 1, job_id, consumers: [...]}` for exactly the three consumer identities. Each consumer has `consumer`, `status` (`captured`, `observed`, `unobservable`, `snapshot_unavailable`), `reason`, `snapshot` (object or null), `digest` (string or null). Live views use `observed`, never `captured`. Missing/expired records are `snapshot_unavailable` / `no_retained_evidence`; unsupported consumers are `unobservable`. Historical reads exclude expired rows even before cleanup. Both endpoints are admin-only, with existing authentication/role enforcement and no new write/upload HTTP endpoint. Frontend shows current provenance and a job-ID historical lookup with explicit unknown/failure text.

Snapshot creation, redaction, persistence and diagnostic emission are guarded so failure never blocks launch. A capture is `captured` only after D1 acknowledges the insert (or an identical retained record is read). Unexpected capture failures return `snapshot_unavailable`, emit a constant sanitized ERROR alert and an append-only local diagnostic event (not canonical snapshot evidence); GitHub Actions additionally gets a constant workflow error annotation. `JAVDB_FORBID_DB_WRITES` is instead an expected zero-write mode: it returns `snapshot_unavailable` / `writes_forbidden` without constructing D1, an ERROR/annotation, or a diagnostic event. No exception contents or config payload enter alerts. Worker console emits the same safe status. Cleanup uses a daily Worker cron and an operator CLI, retaining the fixed 90-day minimum. The Operations-D1 retention deletion runs on the scheduled cleanup, or on a manual apply only when the selected scope is `all` or `operations`; manual `history` and `reports` scopes remain dry-run for snapshots even when their own scoped cleanup applies. Migration precedes deployment; cleanup and capture respect the Python DB-write kill switch. No production migration/deployment is authorized by this implementation task.

## Diagnostic accounting and Python dispatch identity clarification

The diagnostic port observes an existing shared Operations breaker without creating a
registry entry or recording any transport outcomes. An explicit per-port observe-only
mode rejects non-CLOSED state atomically, never waits, probes, rearms, increments
failure counters or clears them on success. Ordinary ports keep their existing
trip/recovery behavior. This closes the gap in the earlier fail-fast-only repair:
bounded acquisition alone did not isolate diagnostic success/failure accounting.

Python remote dispatch resolves an immutable identity once, preserving its existing
precedence: `cfg('GIT_PASSWORD')`, parsed `cfg('GIT_REPO_URL')`, then environment
`GH_ACTIONS_REPO` only if URL parsing fails. The same identity supplies the snapshot
and GitHub client; saved API overrides are not dispatch inputs. Remote `api_process`
evidence contains only the selected token and repository input fields, redacted to
presence/source metadata (including default/absent values), never raw credentials or
repository strings. Local API observations retain their existing resolver scope.
No public schema, Worker behavior, or migration changes are required.

## Alternatives

1. **Selected: per-consumer insert-only D1 records.** Honest observation boundaries, process separation, durable history and simple retention; requires start hooks and cross-backend contract tests.
2. **Parent-only merged snapshots.** Smaller implementation, but falsely equates API resolution with worker consumption; rejected.
3. **Full secret fingerprints or raw config capture.** More comparison detail but exposes credentials or reusable verifiers; prohibited. Encrypted raw snapshots do not satisfy this contract either.

## Consequences

Snapshots are partial operational evidence, never full reproducibility or secret equality proof. Missing D1 does not prevent jobs but is visible as unavailable. Schema versioning and conservative field ownership permit later expansion without silently collecting strings. No permanent SQLite snapshot schema or mirror is introduced. Direct-import and external consumers remain explicitly unobservable. D1 retention cleanup does not delete local diagnostic logs; standard job/log retention applies to those sanitized events.

## Verification

Test conflicting API/module/caller/launch values, immutable history after edits and duplicate capture, all sensitive categories and nested credentials, digest stability under secret changes, source enum validation, D1 failure/kill-switch continuation, 90-day boundary, authenticated admin access, Worker parity and frontend unavailable presentation. Use local SQLite only as a SQL migration test double, never as production authority.

## Status Log

- 2026-09-19: Reserved as an unaccepted audit proposal.
- 2026-09-22: Accepted PO requirements incorporated; independent review required before PR/merge/issue closure.
- 2026-09-26: Review findings on [#318](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/318) and [Web #55](https://github.com/TongWu/JAVDB_AutoSpider_Web/pull/55) resolved; both land together. Apply `javdb/migrations/d1/2026_09_22_add_config_snapshots.sql` to Operations D1 before deploying either backend; production migration and deployment remain operator steps.

## Review amendment: launch coverage and trusted decoding

Worker GitHub dispatch uses `GH_ACTIONS_TIER`, `GH_ACTIONS_TOKEN`, and `GH_ACTIONS_REPO` from environment bindings, not the editable D1 configuration store. A shared resolver returns this exact binding resolution to both dispatch and observation; these keys override any conflicting D1/default observation and have source `environment`, even when absent. All three are metadata-only, so neither repository strings nor credentials enter the snapshot. Resolve once per launch and pass the same resolution to the snapshot adapter and GitHub client. A D1 value is not evidence of an environment binding.

The launch inventory is exhaustive: Python launches local jobs through `POST /api/tasks/daily`, `/api/tasks/adhoc`, and `/api/jobs/spider`, and remote jobs through `POST /api/gh-actions/runs`. Worker remote launches are `/api/gh-actions/runs`, `/api/tasks/daily`, `/api/tasks/adhoc`, `/api/ops/qb/filter-small`, `/api/ops/rclone/run`, `/api/ops/cleanup/stale-sessions`, `/api/sessions/{session_id}/rollback`, and `/api/onboarding/test` for the `qb` and `proxy` components. Python operations, rollback and onboarding checks execute synchronously in-process and do not launch jobs; Worker onboarding `javdb` is an inline check and `smtp` is unsupported. Read/list/cancel routes are not launches. Every actual launch allocates a stable internal `job_id` and captures before subprocess start or GitHub dispatch. Python generic remote dispatch captures its three consumers through one shared bounded Operations-D1 batch: each consumer retains an independent insert/readback result, a completed batch degrades only a conflicting consumer, and a transport/batch failure reports every unacknowledged candidate unavailable; the connection is always closed. Remote dispatch persists both CLI and launched-job consumers as unobservable. Successful dispatch receipts expose typed `job_id` and `config_snapshot_status`; onboarding keeps its existing details receipt and also exposes the typed top-level receipt. Snapshot failure remains nonblocking and returns `snapshot_unavailable` with a constant sanitized alert, except for the expected write-forbidden mode above. Completed local metadata preserves that status.

Reason identifiers are a finite enum: `not_observed_in_this_process`, `capture_failed`, `writes_forbidden`, `observation_failed`, `no_retained_evidence`, `storage_unavailable`, `invalid_evidence`. Captured/observed evidence requires a null reason and a validated snapshot/digest; unobservable evidence requires `not_observed_in_this_process` and null payload/digest; unavailable evidence uses one of the remaining reasons and null payload/digest. The not-yet-deployed migration enforces the persisted subset with an explicit SQL CHECK. Decoders treat storage as untrusted, validate the complete redacted representation and digest, and replace invalid rows with `snapshot_unavailable` / `invalid_evidence` without echoing or logging their text; an unknown persisted consumer is dropped rather than escaping or being reclassified as a known consumer. The frontend renders only recognized reason identifiers and announces successful refresh/lookup through localized polite live status.

Regression evidence must cover each launch surface, conflicting D1/environment values, malformed persisted rows carrying secret canaries, completion metadata, accessibility announcements and causal negative controls. Migration deployment and independent review remain separate gates.

Generic workflow inputs can contain arbitrary credentials. Adding tracking for generic dispatch must not introduce a second raw-input store: dispatch these inputs to GitHub, but leave the new generic job tracking inputs null. Existing specialized job metadata is outside the snapshot representation.

## Final review amendment: diagnostic waits and identical replay

A transport timeout does not bound the shared D1 circuit-breaker acquisition: the normal port can wait for the full recovery window before attempting HTTP. Diagnostic snapshot connections must instead atomically fail fast whenever that breaker is not CLOSED, without probing, waiting, changing its state or bypassing D1 authority. Ordinary storage clients retain their recovery behavior. Diagnostic HTTP attempts retain the three-second transport timeout and no retries; this is not a universal wall-clock deadline for DNS, configuration resolution or filesystem alerts. An already OPEN breaker adds zero probe/wait time to the entire capture-before-launch path, which returns `snapshot_unavailable` and the sanitized alert before launch continues. Historical snapshot reads execute in FastAPI's worker thread pool so synchronous D1 I/O cannot block its event loop.

An insert acknowledgement can be a conflict no-op, so it alone does not prove this attempt was captured. On every insert/read acknowledgement, both backends validate the retained record and compare its canonical redacted payload and digest with the attempted snapshot, including timestamp and consumer. Only identical replay returns `captured`; a changed timestamp, field, source, digest or persisted state fails closed as `snapshot_unavailable` with null payload/digest. Repository mismatch uses the existing `invalid_evidence` reason; guarded launch capture reports `capture_failed` and emits the constant alert. No old or attempted payload or exception text is exposed by the failed capture. A separate authorized historical read may still return the original valid evidence. Unobservable writes likewise require the retained record to be unobservable with the fixed reason and null payload/digest. Conflicts never overwrite rows or refresh expiry. This comparison concerns only redacted representations and never establishes secret equality.

Verification uses an already OPEN real breaker with a virtual clock on the complete launch path, event-gated concurrent FastAPI requests, and paired identical/mismatched replay tests against the real SQL schema. Causal ablations must restore the offending wait, async route, or unchecked conflict and fail the corresponding regression, followed by byte-exact restoration and passing checks.

## Full-suite verification amendment: isolated imports and D1-only schema

The full-suite CI exposed two test-harness assumptions. Auth startup tests reload
or reimport the shared module, replacing functions already captured by FastAPI
and leaving stale parent-package bindings and process-secret state. Those tests
must restore the original module namespace, module-cache entries, parent binding
and ephemeral-secret state after each case, including failed startup; production
authentication and consumer authorization tests remain unchanged.

The legacy migration coverage gate assumes every D1 table belongs in the local
bootstrap DDL. ConfigSnapshots deliberately does not: it is job-scoped diagnostic
evidence in Operations D1, independent of Session rollback. Apply its verbatim
D1 migration only to the disposable SQL test database before checking **all**
migration columns, without exempting the table or adding local production DDL.
Pin the absence of a local bootstrap table, its composite identity, expiry index,
UPDATE rejection and unchanged captured/unobservable records across real Session
rollback. Existing migration/repository tests retain constraint, replay and
retention coverage. SQLite is a SQL test double here, never a capture fallback or
source of authority; production storage and the paired Worker contract do not change.

## Review amendment: CLI evidence ownership and dispatch validation order

A first repair for standalone launches made the CLI start hook write `api_process`
as unobservable on every start. That was wrong for an API-launched child: its
parent had already captured `api_process` for the inherited job ID, so the
conflict readback degraded to `invalid_evidence` and every normal API launch
raised a false ERROR alert.

- A child that inherits a valid job ID records only `cli_accessor` and
  `launched_job`. The parent alone owns `api_process`; a failed parent capture
  therefore stays `snapshot_unavailable` instead of being relabelled unobservable.
- A standalone launch generates a `cli-` ID, for which no API process exists. It
  persists `api_process` as `unobservable` / `not_observed_in_this_process`, so
  history does not report that consumer as `no_retained_evidence`.
- CLI start capture uses the same bounded shared batch as remote dispatch: one
  Operations-D1 request, independent field-builder and readback results, and every
  unacknowledged candidate unavailable after a transport/batch failure. It never
  retries consumers serially before spider/pipeline work starts.
- Python generic remote dispatch validates its token and repository (client
  construction, no network I/O) before capture. The 503
  `gh_actions.config_missing` response never returns a job ID, so evidence
  captured first would be unreachable yet retained for 90 days. Capture still
  precedes the GitHub dispatch call.

No public schema, enum, migration or Worker behavior changes; the Worker already
decodes unobservable rows for every consumer.
