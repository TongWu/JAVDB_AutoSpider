# Production storage profile implementation plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task in the dispatched isolated worktree.

**Status:** Implemented — local verification complete; publication evidence is recorded in the central task-15 report
**Related:** [ADR-058](ADR-058-production-storage-test-profile.md)
**Goal:** Detect physical routing, request persistence, and recovery schedule defects offline.
**Architecture:** Three migration-derived temporary databases sit behind a small D1-shaped adapter. Named one-shot control points schedule faults and interleavings around actual production consumers, session routing and recovery primitives.
**Tech Stack:** Python, pytest, sqlite3, GitHub Actions.

## Global constraints

- D1 migrations are authoritative; no production data, credentials or network.
- Keep production fixes #285/#291/#293 outside this change.
- Use three physically distinct files; no cross-database or cross-request transaction.
- Batches default to 50 statements with a configurable bound of 1..50.
- PR test step budget: 3 minutes; extended scheduled test step: 10 minutes.
- Strict xfail is limited to exact known invariants for #285/#291/#293; positive controls must pass and `--runxfail` must expose failures.
- Developer docs are paired; this IMP is English only.

## Task 1: Migration-backed adapter and control contracts

**Files:** Create `tests/storage_profile/{__init__,conftest,schema,fake_d1,controls,test_contract}.py`; modify `pytest.ini`.
**Interfaces:** `StorageProfile(root: Path, batch_limit=50)`, `.connect(logical_db)`, `.paths`, `.controls`, `.close()`; `Controls.once(point, callback, logical_db=None, sql_contains=None)` and `.hit(point, logical_db=None, sql=None)`. Adapter exposes `execute(sql, params=())`, `executemany(sql, params)`, `batch_execute(statements)`, `commit()`, `rollback()`, `close()` and D1Cursor output.

- [x] Write contract tests for distinct paths, wrong-database failure, TEXT identifiers, cursor dictionaries/metadata, persisted writes surviving rollback, failed requests, atomic batches, earlier chunk survival, after-persist acknowledgement loss and one-shot controls.
  ```python
  with pytest.raises(InjectedFailure):
      conn.execute(insert_sql, params)
  conn.rollback()
  assert observer.execute(select_sql).fetchone()["count"] == 1
  ```
- [x] Run `python3 -m pytest tests/storage_profile/test_contract.py -q`; first establish RED with unimplemented adapter behavior, record exact failures.
- [x] Build schema from selected CREATE statements in the three 2026-05-13 D1 rebuild migrations and replay reports event/CommittedAt migrations. Reject absent selected table definitions. Execute each fake request inside one short local transaction; commit before the after-persist checkpoint, roll back on SQL errors only. Split batches at the configured bound. Reject caller transaction/ATTACH SQL.
- [x] Override only this directory's inherited `_isolate_sqlite`, patch the D1 connection factory behind real routing, isolate REPORTS_DIR and cached connection/lazy module state, and prohibit outbound socket connects.
- [x] Run contract tests to GREEN; inspect cross-connection reads and row metadata rather than mock call counts.
- [x] Commit adapter, schema, controls and contract tests with `test(storage): add migration-backed D1 request profile`.

## Task 2: Real-code audit scenarios and causal controls

**Files:** Create `tests/storage_profile/test_audit_scenarios.py` and `test_extended.py`.
**Consumes:** Task 1 profile fixture and controls.
**Produces:** Issue-bound strict-xfail tests and passing controls; deterministic batch/fault matrix.

- [x] Seed synthetic TEXT SessionIds into the reports migration table and pending rows into history. Call real `commit_session` with `drop_pending=True`; only the exact missing Pending table routing exception converts to the #291 invariant exception. Assert pending row preservation and unchanged session on failure.
- [x] Emit a real PipelineEvent via production store/repositories, inject a failure before the cursor INSERT, verify the first summary increment persisted and cursor stayed zero, then retry. Only a final count different from one raises the #293 invariant exception. Run the same consumer twice without the fault as a positive control.
  ```python
  controls.once("before_execute", fail, logical_db="reports",
                sql_contains="INSERT INTO EventConsumerCursor")
  ```
- [x] Schedule a real append at the compaction rotation boundary using a one-shot callback. Verify the real D1 recovery gate blocks before compaction, then require the appended pending event to remain and keep the gate blocked. Only lost-event/false-gate invariants raise the #285 exception. Include the same append before the snapshot as a passing schedule control.
- [x] Run `python3 -m pytest tests/storage_profile/test_audit_scenarios.py --runxfail -q`; require precisely the three known invariant failures. Then run without `--runxfail`; require positive controls passing and precisely three strict xfails.
- [x] Add `storage_extended` cases varying batch limits and injected failure positions; compare surviving rows with independently calculated completed-chunk expectations.
- [x] Run causal adapter ablations (collapse physical paths / remove persistence / break batch atomicity), capture nonzero exits, restore exact bytes and rerun GREEN.
- [x] Commit with `test(storage): expose audit storage invariants and scheduled fault matrix`.

## Task 3: Bounded CI, paired docs and delivery

**Files:** Create `.github/workflows/storage-profile.yml`; create `docs/handbook/{en,zh}/developer/storage-test-profile.md`; update paired `pipeline-test-harness.md` navigation and `scripts/ci/wiki_mapping.json` (there is no separate testing handbook page).

- [x] Add a read-only-permission workflow with PR/push path filters for storage, events, D1 migrations, profile/tests configuration and the workflow itself. Use pinned existing checkout/setup actions and a three-minute fast test step; schedule/manual selects extended cases with a ten-minute bound. Avoid adding secrets or production setup.
- [x] Document supported semantics, selected migration subset, no-service-fidelity claims, local fast and extended commands, strict xfail removal policy and fault control example in paired handbook files.
  ```sh
  python3 -m pytest tests/storage_profile -m 'not storage_extended'
  python3 -m pytest tests/storage_profile -m storage_extended
  python3 -m pytest tests/storage_profile/test_audit_scenarios.py --runxfail
  ```
- [x] Verify fast, extended and bounded existing consumer/recovery unit tests, YAML syntax and local documentation links; inspect diff for production changes or secrets.
- [x] Update this IMP's checked steps/status; commit docs/CI, refresh origin/main, inspect drift and rerun affected checks if necessary. Push only the dispatched branch; verify remote OID and clean tree.
- [x] Write central `task-15-report.md` with base/head, command/exits, raw known failures, causal restoration proof, elapsed times and limitations. Check coordinator inbox and send worker_done exactly once; no PR/merge/issue closure.

## Verification record

- Fast profile: 20 passed, 3 issue-specific strict xfails; 40 extended cases excluded by default.
- Extended matrix: 40 passed.
- Raw audit probes with `--runxfail`: exactly B03/B09/B11 fail, and all three positive controls pass.
- Bounded existing-unit/profile runs in both orders: 56 passed, 3 xfails, with no observed fixture-state leak.
- Request-persistence, batch-atomicity and routing ablations each fail the relevant contract; adapter restored byte-for-byte before GREEN.
- This implements test infrastructure only; it does not resolve the three production defects. CI execution and independent integration review are outside the local verification claim.
