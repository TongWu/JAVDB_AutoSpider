# D1 Rehearsal Implementation Plan

> **For agentic workers:** Use executing-plans inline, with test-driven-development for each task; independent review is owned by the coordinator.

**Goal:** Restore three separately captured D1 SQL backups into verified disposable targets and emit bounded integrity evidence.

**Architecture:** Separate pure artifact validation/evidence from an explicit-account D1 transport and lifecycle orchestrator. CLI exposes capture, rehearse and cleanup without application config imports or production restore commands.

**Tech Stack:** Python standard library, requests, installed Wrangler, pytest synthetic transports.

**Related:** [ADR-062](ADR-062-d1-backup-restore-rehearsal.md)
**Status:** Internal-review mutation-confirmation repair implemented and verified; independent review pending

## Global Constraints

- Rehearse and cleanup default to local-only preview with no transport, credentials, remote calls or artifact writes. Target mutation requires explicit apply and exact rehearsal account confirmation before transport construction, with the same guard in the lifecycle API.
- D1 remains authoritative; local SQL interpretation only establishes expected artifact content.
- No live production access in development; no PR, merge or issue closure before independent review.
- Dedicated target account distinct from production/source accounts; fresh creation receipts and live metadata for every mutation.
- Three databases, version 1 manifest, explicit skew and unverifiable checks; seven-day retention.
- SQL limit 64 MiB; invariant projection limit 100,000 rows/table; Wrangler timeout 900s; REST timeout 30s.

## Task 1: Artifact and evidence boundary

**Files:** Create `javdb/storage/d1_rehearsal_evidence.py`; test `tests/unit/test_d1_rehearsal.py`.
**Interfaces:** `inspect_sql(sql: str) -> dict`; `inspect_database(query) -> dict`; `check_invariants(databases: dict) -> list[dict]`.

- [x] Write synthetic SQL fixtures for all three databases with actual Id/SessionId/ReportMovieId columns. Assert clean fixtures pass and damaged child references, terminal pending rows, invalid states and missing tables fail.
- [x] Run `python3 -m pytest tests/unit/test_d1_rehearsal.py -q`; observe missing functionality RED.
- [x] Implement safe in-memory artifact parsing, schema SHA-256, counts, bounded projections and named invariant results. Keep projections out of persisted evidence.

```python
assert any(c['name'] == 'reports.ReportTorrents.parent' and c['status'] == 'failed'
           for c in check_invariants(damaged))
```

- [x] Re-run focused tests to GREEN and review the diff.

## Task 2: Ownership and lifecycle

**Files:** Create `javdb/storage/d1_rehearsal.py`, `javdb/storage/d1_rehearsal_transport.py`; extend `tests/unit/test_d1_rehearsal.py`.
**Interfaces:** `capture(policy, backend, output) -> dict`; `rehearse(policy, bundle_dir, backend, output, *, apply=False, confirm_account=None) -> dict`; `cleanup(policy, manifest_path, backend, apply=False, now=None, *, confirm_account=None) -> dict`.

- [x] Write synthetic backend with observable mutations. Reject production accounts/IDs, source overlap, missing inventory, changed creation identity, malformed hashes and unsupported SQL before imports. Assert partial failures preserve receipts and seven-day cleanup never deletes early.

```python
with pytest.raises(ValueError):
    rehearse(unsafe_policy, bundle_dir, backend, output)
assert backend.mutations == []
```

- [x] Run focused tests for RED.
- [x] Implement strict identifiers, new target creation, durable progress, REST metadata/query/create/delete, isolated Wrangler environment with explicit config and remote-only commands. Redact failures to stage/type; preserve unknown orphan names.
- [x] Re-run focused tests for GREEN. Add transport contract tests for metadata/JSON failures, credential isolation, command construction and timeout propagation.

## Task 3: Operator surface and completion

**Files:** Create `apps/cli/db/rehearsal.py`, paired `docs/handbook/{en,zh}/ops/d1-rehearsal.md`; link from paired rollback docs.

- [x] Add CLI tests for help, explicit token selection, nonzero failed rehearsal and preview-only cleanup.
- [x] Implement argparse subcommands with required policy/bundle/output paths, explicit apply/account confirmation for target mutations and private artifact writes.

```sh
python3 -m apps.cli.db.rehearsal --help
python3 -m pytest tests/unit/test_d1_rehearsal.py -q
```

- [x] Document exact policy/bundle contract, separate accounts/tokens, approval for source export, supported SQL, missing/unverifiable evidence and retention/cleanup commands.
- [x] Run tests, CLI smoke, diff/secret inspection and selected adjacent tests; record limitations and exact base/head in the durable task report.
- [ ] Publication receipt: commit/push and final worker_done are recorded in the external task-19 report after execution.

## Verification record

- 2026-09-22: 53 dedicated synthetic tests passed; 414 tests from the repository impact selector passed (including those 53). The separate D1-schema/selector checks contributed 38 adjacent passing tests.
- Paired handbook code blocks, relative links, Wiki mapping, CLI help, compileall and diff whitespace checks passed.
- No live D1 request was made for this task; provider compatibility and token IAM remain explicitly unverified pending an authorized isolated rehearsal.

## Internal-review repair: explicit target-mutation confirmation

**Files:** `apps/cli/db/rehearsal.py`, `javdb/storage/d1_rehearsal.py`, `tests/unit/test_d1_rehearsal.py`, both ADR languages and paired operator documentation.

- [x] Reproduce the blocker at head `83f32dfc2c4667b0f760446784b0eb49cc5b7d1b` with deterministic constructor/mutation observations: default preview, confirmation alone, missing confirmation, wrong account, whitespace/case mismatch and explicit apply for rehearse and cleanup.
- [x] Reject unconfirmed apply before constructing transport; pass no backend on preview, which reads only local artifacts. Preserve source capture's separate read/export acknowledgment.
- [x] Require `apply=True` and exact `confirm_account` in the lifecycle API before target mutation; use explicit apply in existing mutation tests.
- [x] Run focused tests, repository impact selection, static checks and isolated causal ablations that remove the CLI and lifecycle guards independently; restore byte-exact source after controls.
- [x] Review the complete code/test/doc diff.
- [ ] Publication and settlement receipt: the external task-19-review-repair report records commit/push as Ted, exact commands/exits, base/head and final worker_done after execution.

```sh
python3 -m pytest tests/unit/test_d1_rehearsal.py -q
python3 scripts/ci/select_tests.py --changed-file apps/cli/db/rehearsal.py --changed-file javdb/storage/d1_rehearsal.py --changed-file tests/unit/test_d1_rehearsal.py
python3 -m apps.cli.db.rehearsal rehearse --help
python3 -m apps.cli.db.rehearsal cleanup --help
```

### Repair verification

- 76 dedicated tests passed; the impact-selected suite passed all 437 tests across 19 files (exit 0).
- Independent causal controls removed only the CLI pre-transport guard (8 failures, exit 1) and only the lifecycle guards (6 failures, exit 1). Both source files were restored byte-exact by SHA-256 before the final passing suite.
- Negative controls cover absent/wrong account confirmation, case/whitespace differences, default preview, confirmation without apply, and preview with no credentials. Explicit apply tests observe three create/import pairs or three deletions through the synthetic backend.
- Static checks passed: compileall/AST, CLI help, diff whitespace, paired handbook command blocks/section counts, relative links and confirmed-apply operator examples. No live D1 operations or PR actions were performed.
