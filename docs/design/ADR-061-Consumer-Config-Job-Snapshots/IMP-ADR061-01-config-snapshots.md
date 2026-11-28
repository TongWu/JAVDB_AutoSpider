# Consumer Configuration Snapshots Implementation Plan

> **For agentic workers:** Use executing-plans inline in the dispatched worker; independent review is coordinator-owned.

**Goal:** Provide honest, immutable, redacted job-start evidence in both backends and the frontend.
**Architecture:** Pure redaction/canonicalization feeds independent consumer observations and an insert-only Operations D1 repository. Application and CLI adapters capture at their own boundaries; admin APIs read retained evidence, with explicit unknown/unavailable results.
**Tech Stack:** Python, FastAPI/Pydantic, D1 SQL, Hono/TypeScript, Vue, pytest, Vitest.
**Status:** Implemented; PR review of every phase below resolved in [#318](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/318) and [Web #55](https://github.com/TongWu/JAVDB_AutoSpider_Web/pull/55). Production Operations D1 migration/deployment remains outstanding. Publication evidence is recorded in task-18-report.md.
**Related:** [ADR-061](ADR-061-consumer-config-job-snapshots.md)

## Global Constraints

- Schema version 1; consumers api_process, cli_accessor, launched_job.
- Diagnostic writes; Operations D1 only; no SQLite production fallback; synchronous acknowledgement.
- Fixed 90-day retention; INSERT only, reject UPDATE; do not extend expiry on duplicate capture.
- Secret-bearing strings/URLs/JSON, sensitive metadata and unknown fields are metadata-only; no credential fingerprints.
- Only reviewed booleans, safe integers and finite enumerations enter values; other data remains presence/source metadata.
- Admin-only reads; no public snapshot upload. Unknown consumers remain explicit.
- Failure returns snapshot_unavailable and emits sanitized diagnostics without failing the launched job.
- No production migration/deployment, PR opening/merge or issue closure; push both scoped branches for review.

## Task 1: Pure evidence and canonical D1 storage

**Files:** Create `javdb/infra/config_snapshot.py`, `javdb/storage/repos/config_snapshot_repo.py`, `javdb/migrations/d1/2026_09_22_add_config_snapshots.sql`, `tests/unit/test_config_snapshots.py`, `docs/api/contract/config_snapshot_golden.json`.
**Interfaces:** `redact_field(key, value, source, sensitive=False) -> dict`; `build_snapshot(consumer, fields, captured_at) -> dict`; `digest_snapshot(snapshot) -> str`; `ConfigSnapshotRepo(conn).insert(job_id, snapshot) -> dict`; `.read(job_id, now) -> list`; `.cleanup(now, apply=False) -> int`.

- [x] Write failing tests for secret categories, canonical digest, source validation, immutable replay, migration UPDATE guard and retention boundary.
```python
assert redact_field('QB_PASSWORD', 'canary-secret', 'config_module') == {
    'key': 'QB_PASSWORD', 'source': 'config_module', 'sensitive': True, 'present': True,
}
assert redact_field('PAGE_END', 7, 'config_module')['value'] == 7
```
- [x] Run `python3 -m pytest tests/unit/test_config_snapshots.py -q`; establish RED for missing behavior.
- [x] Implement allowlisted serialization and repository using parameter bindings, a D1-only connection factory, and `INSERT ... ON CONFLICT DO NOTHING`; return the retained record only for an identical canonical payload/digest replay, otherwise fail closed without replacing it.
```sql
SELECT snapshot_json, digest FROM ConfigSnapshots
WHERE job_id = ? AND expires_at > ? ORDER BY consumer
```
- [x] Run the focused tests to GREEN and retain output evidence.

## Task 2: Independent Python consumers, hooks and admin API

**Files:** Modify `javdb/infra/config.py`, `apps/api/services/config_service.py`, `apps/api/services/task_service.py`, `apps/api/services/spider_jobs.py`, `javdb/spider/app/run_service.py`, `javdb/pipeline/service.py`, `apps/api/routers/config.py`; create `javdb/infra/config_snapshot_capture.py`, `apps/api/services/config_snapshots.py`, `apps/api/schemas/config_snapshots.py`, `apps/cli/db/cleanup_config_snapshots.py`, `tests/unit/test_config_snapshot_consumers.py`; update `.github/workflows/StaleSessionCleanup.yml`.
**Interfaces:** `observed_config_fields() -> list`; `load_runtime_config_with_sources() -> tuple[dict, dict]`; `capture_cli_start(options) -> dict`; `capture_api_start(job_id) -> dict`; `get_consumers() -> dict`; `get_job_snapshots(job_id) -> dict`.

- [x] Add RED tests for API/module/caller divergence, duplicate different defaults, parsed job arguments, parent-child identity and launch continuation on storage failure.
```python
module.PAGE_END = 3
store = {'PAGE_END': 9}
# API evidence must be 9/override_store; cfg evidence must be 3/config_module.
# Child launch end_page=12 is independently observed, not inferred from either.
```
- [x] Add route tests with real FastAPI routing: no authentication -> 401, readonly -> 403, admin -> typed envelope with all three consumers.
- [x] Instrument `cfg()` with immediate redaction; retain distinct observations without retaining raw values. Refactor API resolver to report sources without changing precedence.
- [x] Capture parent evidence before Popen; pass only `JAVDB_CONFIG_SNAPSHOT_JOB_ID`; consume/remove it at child startup. Capture CLI observations and parsed options after imports/argument parsing.
- [x] Guard capture and alerts; never serialize exception text. Preserve unavailable status on D1 failure and kill switch. Hook cleanup into scheduled stale-session cleanup with dry-run semantics for manual runs.
- [x] Run focused and existing config/task/pipeline/spider tests; regenerate OpenAPI with `python3 -m apps.cli.ops.dump_openapi`.

## Task 3: Worker contract and frontend

**Files (Web worktree):** Create `server/services/config-snapshots.ts`, `server/__tests__/config-snapshots.test.ts`, `src/components/settings/ConfigSnapshots.vue`, `tests/unit/config-snapshots.spec.ts`; modify `server/routes/config.ts`, `server/services/job-runs.ts`, job-creating route adapters, `server/worker.ts`, `wrangler.toml`, `src/api/config.ts`, `src/pages/settings/SettingsConfigPage.vue`, locale JSON; copy shared fixture/migration to `server/contracts/` and generate `src/types/api.gen.ts`.
**Interfaces:** `redactField`, `buildSnapshot`, `digestSnapshot`, `captureDispatch`, `readJobSnapshots`, `currentConsumers`, `cleanupSnapshots`; HTTP shapes exactly match Python.

- [x] Write RED tests in real local D1 for immutable history, secrets, failure, 90-day cleanup, admin role gates and shared golden digest.
- [x] Implement independent Worker resolver observations; record CLI/remote runner as unobservable. Capture on each job creation with the request environment, and isolate every snapshot error from dispatch.
- [x] Add daily cron cleanup and equivalent SQL. Use prepared statements and no recovery-as-success path.
- [x] Add frontend API calls and an admin-only component showing current consumers and job-ID history with status, sources, limited scope and non-secret digest semantics; test unavailable results.
- [x] Run `npm run test:server -- server/__tests__/config-snapshots.test.ts`, `npm run test:unit -- tests/unit/config-snapshots.spec.ts`, both typechecks and contract tests.

## Task 4: Documentation, verification and delivery

**Files:** Update paired `docs/handbook/{en,zh}/developer/api-reference.md`, `CONTEXT.md`, `docs/README.md`; add Web `docs/config-snapshots.md`; update this checklist. Durable evidence goes to the coordinator-requested `task-18-report.md` outside the repositories.

- [x] Document migration-before-deploy, fixed retention, no D1 fallback, observable scopes, launch ID lookup, admin access, sanitized failure alerts and digest limitations in both languages.
- [x] Run `git diff --check`, focused Python suite, relevant Worker suite, frontend test/build/typechecks, shared fixture byte comparison and D1 Write-Class validator.
- [x] Review complete diff and secret canary assertions. Record untested production deployment/real D1 boundaries explicitly.
- [x] Commit with Ted <ted@wu.engineer>, push each current feature branch, verify remote OIDs equal local HEADs and trees are clean.
- [x] Write task-18 report with exact bases, both SHAs, commands/results, limitations and independent-review gate; check coordinator messages and send worker_done exactly once.


## Verification record (2026-09-22)

- Python targeted suite: 106 passed (including 30 new evidence/consumer tests).
- Worker targeted suite: 37 passed; expanded snapshot-only suite: 9 passed.
- Frontend evidence component plus existing config-store tests: 9 passed; OpenAPI contract: 11 passed.
- Both TypeScript typechecks and production build passed; targeted ESLint passed after formatting.
- D1 Write-Class gate and cross-repository migration/golden byte comparison passed.
- Chromium visual QA rendered current and unavailable historical evidence; the HTML pattern v-mode regression was reproduced by ablation and fixed.
- Production D1 migration/deployment and independent review have not been performed.

Publication: both feature branches pushed and the durable task-18 report prepared; independent review remains coordinator-owned.

## Review repair phase (2026-09-22)

**Status:** Implemented and verified; independent re-review pending. Supersedes the original verification for affected behavior.

1. Amend both ADR languages before code: actual Worker environment resolution, exhaustive launch inventory, finite reason/status contract and fail-closed decode.
2. Add failing Python/Worker tests for unknown persisted reason and payload canaries, SQL reason CHECK, all launch receipts/capture-before-dispatch, environment/D1 conflicts and completed metadata.
3. Implement a shared Worker environment resolver consumed by dispatch and snapshot capture; return typed job receipts on every launch. Add Python remote capture with explicit unobservable consumers; retain local completion status.
4. Narrow reason/source types and generated OpenAPI/TypeScript artifacts. Validate persisted status/reason/payload/digest before returning evidence; do not log untrusted row text. Synchronize the unreleased D1 migration and golden contracts.
5. Add localized polite live success status and component accessibility tests; guard UI reason display against unknown input.
6. Update paired handbook and Web documentation. Run focused Python, Worker, frontend, contract, typecheck, build, static, migration, locale and browser visual checks, plus byte-restored causal negative controls.
7. Review full diffs, commit/push both existing branches, verify remote heads and clean trees; write a separate repair report with exact commands/exits and evidence. No PR or merge; coordinator owns independent review.


### Repair verification

- Python focused regression: 193 passed; Worker launch/evidence and route regression: 86 passed.
- Frontend evidence/store plus three-locale parity: 12 passed; shared OpenAPI contracts: 11 passed.
- Both TypeScript checks, production build, warning-free targeted ESLint, migration classification, cross-repository SQL/golden identity and diff checks passed.
- Six causal controls failed with exit 1 when the responsible behavior was removed; each file was restored byte-for-byte and its test passed with exit 0 (Python generic launch, completed metadata, Worker generic launch, environment resolution, row decode, accessible success status).
- Chromium rendered environment presence metadata, table caption, current/history evidence and both polite success announcements without exposing synthetic secret canaries.
- CICD integrates main `5469702f7f9fb4066c079a381c166e38b8a0f864`; Web main remains `3f5050ad4a0835c72681315281ddedc641c61d87`.
- Final heads, full commands/exits, patches and hashes are recorded in the separate `task-18-repair-report.md` and evidence directory. Production migration/deployment and independent re-review remain outstanding.

Final security follow-through: add a canary regression proving generic workflow inputs reach only the dispatch client, never the newly created job tracking row or snapshot.

## Final HOLD repair phase (2026-09-22)

**Status:** Implemented and locally verified; independent re-review pending. No schema/enum changes.

### 1. Bound diagnostic breaker acquisition

**Files:** `javdb/storage/d1_circuit_breaker.py`, `javdb/storage/d1_port.py`, `javdb/infra/config_snapshot_capture.py`, `tests/unit/test_config_snapshot_consumers.py`, `tests/unit/test_d1_circuit_breaker.py`.

- [x] Add a regression using the real shared endpoint breaker, virtual sleep/monotonic clock, already OPEN state, and real `task_service._spawn_job`; assert zero virtual delay/probes/HTTP attempts, launch receipt and persisted `snapshot_unavailable`, and sanitized alert.
- [x] Run the regression RED; the old implementation advances the virtual clock through the recovery window.
- [x] Add `D1PortConfig.breaker_fail_fast: bool = False`; snapshot connections set it true. Add keyword-only `wait: bool = True` to `D1CircuitBreaker.acquire`; under its existing lock, reject non-CLOSED state when `wait=False` before any state change/probe/wait. Pass `wait=not self._config.breaker_fail_fast` from the port.
- [x] Run GREEN plus existing breaker/port and snapshot tests, preserving normal client recovery semantics and disabled/CLOSED behavior.

### 2. Keep synchronous snapshot reads off the event loop

**Files:** `apps/api/routers/config.py`, `tests/unit/test_config_snapshot_consumers.py`.

- [x] Use real ASGI routing with admin authentication override and an event-gated synchronous `read_retained` double. While the history read is held, an independent async endpoint must complete before the hold is released; bound test teardown with a watchdog and assert the read runs on a different thread.
- [x] Run RED against `async def get_config_job_snapshots`; change only this route to `def get_config_job_snapshots`; run GREEN and existing admin/validation tests.

### 3. Verify identical replay in both repositories

**Files:** `javdb/storage/repos/config_snapshot_repo.py`, `tests/unit/test_config_snapshots.py`, `tests/unit/test_config_snapshot_consumers.py`; Web `server/services/config-snapshots.ts`, `server/__tests__/config-snapshots.test.ts`.

- [x] Replace the misleading changed-value replay GREEN expectations with identical replay success and changed field/timestamp/source/state rejection tests; assert null response payload/digest, unchanged stored row/expiry and canary-free alerts.
- [x] Run paired RED. Compare decoded canonical snapshot and digest with the attempted canonical snapshot and digest before returning captured; return `invalid_evidence` on mismatch. Require matching unobservable status for unobservable writes. In Worker `captureDispatch`, check the insert result and retained remote statuses before success so an ignored mismatch cannot become captured.
- [x] Run paired GREEN; ablate each production fix individually, record the expected failure, restore exact bytes and rerun.

### 4. Document and publish the bounded repair

- [x] Update paired API handbook and Web snapshot documentation for identical replay and diagnostic/event-loop behavior; retain existing enum, migration and generated contract artifacts unchanged.
- [x] Run focused Python, Worker, UI, contracts, both TypeScript checks, build, lint, migration classification, paired SQL/golden equality and base-to-head diff checks. Recheck ADR-058 profile together with focused units.
- [x] Review full paired diffs and exact base/head provenance; commit with Ted <ted@wu.engineer>, push existing branches, verify clean trees and remote OIDs. Record commands, exits, causal evidence and remaining review boundary externally; do not reply/resolve threads or merge.
- [x] Restrict the CICD snapshot-retention deletion to scheduled cleanup and manual `all`/`operations` apply scopes; keep manual `history`/`reports` snapshot cleanup dry-run, with a workflow matrix regression and causal guard.

### Final HOLD verification record

- Source-valid RED: the complete Python launch waited 900 virtual seconds behind an already OPEN breaker; the blocked historical route prevented a concurrent ping until watchdog release; Python and Worker each failed six mismatched-replay regressions.
- GREEN after repair/restoration: combined ADR-058/Python/snapshot/transport suite 172 passed with the three existing ADR-058 strict xfails; extended profile 40 passed; Worker focused suite 70 passed; UI 10 passed; contract 11 passed.
- Six individual causal ablations failed as expected (breaker option, event-loop dispatch, Python comparison, Worker comparison, Worker capture-result check, remote-state check); every source file was restored byte-for-byte.
- Both typechecks, production build, targeted Python/Worker lint, D1 Write-Class, paired migration/golden equality, regenerated unchanged OpenAPI, locale/heading/local-link checks and exact-base checks passed.
- Runtime limits remain explicit: fail-fast eliminates breaker wait, not arbitrary DNS/filesystem wall-clock time; no production migration, deployment or live dispatch was tested. Publication heads and raw commands/exits are recorded in the external task-18-hold-repair report.

## CodeRabbit review repair (2026-09-22)

**Status:** Implemented; final full verification and publication remain pending.

- [x] Add RED/GREEN regressions proving generic Python remote dispatch uses one six-statement Operations-D1 batch on one connection, closes that connection, and preserves per-consumer readback degradation.
- [x] Add a RED/GREEN regression proving `JAVDB_FORBID_DB_WRITES` returns `writes_forbidden` without D1 construction, an ERROR/Actions annotation, or a local diagnostic event.
- [x] Add a RED/GREEN regression for an untrusted unknown persisted consumer: the row is skipped without escaping and is never supplied to `empty_consumer` as a known identity.
- [x] Amend ADR-061 and the paired developer handbook for the bounded batch, expected zero-write mode, and fail-closed unknown-consumer rule. No public schema, enum, migration, Worker, or frontend contract changes are needed.

## Breaker accounting and Python dispatch resolver repair (2026-09-22)

**Status:** Implemented and locally verified; independent re-review remains coordinator-owned.

- [x] Establish source-valid RED for diagnostic threshold crossing, success accounting, registry creation, non-CLOSED observation, and conflicting dispatch inputs.
- [x] Add a per-port observe-only breaker mode; inspect existing shared state without registration or outcome accounting. Keep normal port trip/recovery unchanged.
- [x] Resolve immutable Python dispatch identity once with source metadata and share it between evidence and the GitHub client. Preserve existing precedence and expose only selected input presence/source metadata.
- [x] Correct paired developer cleanup wording to scheduled plus manual apply with `all`/`operations` only.
- [x] Run focused breaker/port/snapshot/consumer/dispatch/storage, Worker/UI/contract/type/static/build/parity gates and individual causal ablations with byte-exact restoration.

Verification: initial RED 7 failed/6 passed; four causal ablations failed with
4/3/3/3 expected failures and source bytes restored. Focused Python suite: 373
passed plus 3 existing strict xfails; extended storage: 40 passed; restored
consumer/breaker/workflow gate: 160 passed; config compatibility: 122 passed.
Worker: 52 passed; UI/locale: 12 passed; contract: 11 passed. Both typechecks,
build, targeted static checks, Write-Class and byte-exact OpenAPI/types/SQL/golden
parity passed. Web remains unchanged. Exact publication/provenance and raw
commands/exits are recorded externally in `task-18-breaker-resolver-fix-report.md`.
Delivery is limited to the existing CICD branch; no thread replies/resolution,
merge, issue closure, deployment, production migration or real dispatch.

## Full-suite CI isolation and schema coverage repair (2026-09-22)

**Status:** Implemented and locally verified; publication evidence is in the external full-suite CI repair report. Independent review remains coordinator-owned.

- [x] Reproduce all 21 failures from run 35670761077 on Python 3.11 with the ordered library/auth/consumer/rollback group; snapshot tests alone pass.
- [x] Amend both ADR languages before code: restore auth import state at the mutating tests, and apply the canonical D1 migration only in the disposable SQL test harness.
- [x] Add a source-valid ordered auth regression covering module/function identity, parent binding and process-secret restoration; retain real unauthenticated/readonly/admin and concurrent-route assertions.
- [x] Add a D1-schema fixture to the full-fidelity coverage gate with no table exemption; pin no local bootstrap schema, composite key/index/trigger and Session rollback preservation.
- [x] Run RED/GREEN, exact failing groups, broad Python 3.11 tests and individual causal ablations with byte-exact restoration; compare the fixed-date library failure against exact origin/main.
- [x] Verify paired Worker tests and migration/golden/OpenAPI artifacts, refresh main and review the diff for normal publication on the existing branch. Final heads, push receipts and clean-tree checks are recorded externally; do not merge.

Verification: Python 3.11 full suite with coverage completed with 6,115 passed,
74 skipped, 40 default-marker deselections and 4 existing xfails; its sole failure
is the fixed-date library trend case reproduced on exact main `e100d387`.
The restored ordered regression group passed 86 tests (only that proven baseline
case deselected); schema/repository tests passed 47. All five causal ablations
failed as expected and restored exact bytes. Web full server tests passed 484
with two date failures also reproduced on exact Web main (432 passed / the same
two failed); UI and contract suites each passed 11, and both typechecks passed.
Migration classification, static checks and paired artifact equality passed.
No production/auth/storage/API/Worker behavior changed; handbook updates are
unnecessary because this repair changes only test isolation and verification.

## CLI ownership, dispatch order and route-introspection repair (2026-09-24)

**Status:** Implemented and locally verified; independent review remains coordinator-owned.

- [x] Walk effective FastAPI routes (`tests.api_route_helpers.iter_effective_routes`) in the synchronous-receipt contract test: FastAPI 0.141 lists included routers lazily, so `app.routes` has no `path`. Discover every `RemoteJobReceipt`-typed route and require `response_model_exclude_none`.
- [x] Validate the Python dispatch identity (build the GitHub client) before `capture_remote_start`, so a 503 config error leaves no unreachable snapshot rows; capture still precedes `dispatch_workflow`.
- [x] Scope CLI `api_process` evidence: an inherited parent job ID records only `cli_accessor`/`launched_job`; a standalone `cli-` ID records `api_process` as unobservable. Capture through one `capture_many` batch instead of three serial captures.
- [x] Pass `OPERATIONS_DB_PATH`/`REPORTS_DB_PATH` explicitly in the ConfigSnapshots rollback-fidelity tests.
- [x] Amend both ADR languages and the paired developer handbook. No public schema, enum, migration, OpenAPI or Worker change.

Verification: the route contract fails when one route drops `response_model_exclude_none`;
the dispatch-order regression fails with 3 orphan rows on the previous order; the CLI
regressions fail against the previous hook (serial opens `[1, 1, 1]`, conflicting
`api_process` degraded) and against each single-branch ablation. Every source file
was restored byte-for-byte. Focused Python suite: 626 passed; auth import isolation:
1 passed; regenerated OpenAPI is byte-identical.

## Integration with API override propagation (#314) (2026-09-26)

**Status:** Implemented and locally verified.

Merging `main` brought [#314](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/314), which gives API-spawned children an explicit override store (`JAVDB_API_CONFIG_STORE_PATH`) that `cfg()` reads before `config.py`. Both changes edited the same accessor and launchers:

- [x] `cfg_with_source()` resolves the explicit override first and records it as `override_store`, so CLI evidence in an API-launched child reports the saved value it actually read; `config_module` and `default` are unchanged.
- [x] `_spawn_job()` and `_run_spider_job()` launch with `build_api_child_env()` plus `JAVDB_CONFIG_SNAPSHOT_JOB_ID`; neither variable displaces the other.
- [x] `_spawn_job()` builds that environment, which validates the override store, before `capture_api_start()`, so a launch refused for its store leaves no evidence for a job that never ran (the same rule as the dispatch-order repair above).
- [x] `submit_spider_job()` validates the store the same way before `capture_api_start()`; a refused store returns 503 without evidence or a running job (PR #318 review `discussion_r4109860322`).

Verification: the child `cfg_with_source()` regression, the launcher environment assertions and both refused-store regressions each fail when the merge resolution is reverted (override ignored, job ID dropped, capture before validation).
