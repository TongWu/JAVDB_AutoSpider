# Production storage test profile

The offline [ADR-058](../../../design/ADR-058-Production-Storage-Test-Profile/ADR-058-production-storage-test-profile.md) profile exercises storage behavior that the shared unit-test SQLite fixture cannot represent. It uses synthetic data in three physically distinct temporary databases; D1 migrations are the schema authority. No credentials, production database, Rust extension or network access are required. Install the normal developer dependencies from `requirements.txt` first.

## Run locally

```bash
# Fast contracts, actual production callers, and known defect probes
python -m pytest tests/storage_profile -m 'not storage_extended' -ra

# Larger deterministic batch/failure matrix
python -m pytest tests/storage_profile -m storage_extended -ra

# Show raw invariant failures for the three tracked production defects
python -m pytest tests/storage_profile/test_audit_scenarios.py --runxfail -ra
```

The default pytest options exclude `storage_extended`; an explicit `-m storage_extended` overrides that selection. Existing unit fixtures remain unchanged. `.github/workflows/storage-profile.yml` runs fast cases on relevant PRs/pushes with a three-minute test-step timeout, and extended cases weekly/on manual dispatch with a ten-minute timeout. Dependency setup has a separate allowance within the fifteen-minute job bound. These are ceilings, not guarantees of total runner latency. Public-mirror publication strips the weekly schedule via `.publish-config.yml`; manual and relevant PR/push checks remain available.

## Supported semantics

| Surface | Behavior |
| --- | --- |
| Routing | Explicit history/reports/operations names, physically separate files; unknown database or missing table fails |
| Single request | Persists before acknowledgement, visible through another connection; caller rollback cannot undo it |
| Batch | Atomic within one database and one chunk; configurable 1..50 statement limit (default 50); earlier chunks survive a later failed chunk |
| Results | Production D1Cursor dictionary rows, changes/last-row-id metadata; empty queries return no rows |
| Faults | One-shot before-execute and after-persist callbacks, filtered by logical database and SQL fragment |
| Scheduling | Named caller checkpoints plus bounded Events/Barriers; no sleep-based race timing |

Explicit transaction/ATTACH SQL and writable PRAGMAs are rejected. `commit()` and `rollback()` do not invent a wider transaction. Unsupported policy/buffering arguments fail visibly. The fake is a test dependency, never a selectable production backend.

## Schema ownership and extension

`tests/storage_profile/schema.py` is the coverage manifest. It bootstraps selected CREATE TABLE/INDEX statements from maintained D1 `2026_05_13_session_id_to_text_{history,reports,operations}.sql`, renaming rebuild targets to final table names and omitting historical DML and retired audit tables. It then applies the reports event-spine, CommittedAt and BFR-047 summary-idempotency migrations verbatim. It contains no copied column definitions from SQLite initialization.

The supported subset includes history/pending tables; ReportSessions, ReportMovies and session statistics; DedupRecords, PikpakHistory and InventoryAlignNoExactMatch; and PipelineEvent, EventConsumerCursor, RunEventSummary and RunEventSummaryAppliedEvent. It is not a complete current production schema or a historical upgrade rehearsal. Add table coverage and any subsequent affecting migrations to the manifest before testing a new repository; keep schema assertions with the scenario. Never seed missing columns by copying the local SQLite initializer.

## Write a fault scenario

```python
from tests.storage_profile.controls import InjectedFailure


def fail_cursor(**context):
    raise InjectedFailure("cursor progress unavailable")


def test_projection_boundary(profile):
    profile.controls.once(
        "before_execute", fail_cursor,
        logical_db="reports", sql_contains="INSERT INTO EventConsumerCursor",
    )
    # Invoke the actual consumer/repository; then assert persisted data
    # through a fresh connection, not only calls made to a mock.
```

Use the `profile` fixture for direct repository injection. Use `routed_profile` to exercise real `get_db` routing and context-manager behavior while replacing only D1 connection construction. `profile.controls.hit("before_rotation", logical_db="history")` can be installed at a file-operation seam to order snapshot, append and rotation explicitly. The B03 probe uses this explicit interleaving; the adapter contract separately verifies a real threaded observer with bounded Events.

## Known defects and assertions

| Probe | Classification | Expected invariant |
| --- | --- | --- |
| B09 / [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291) | Authoritative pending/session state | Drop pending through history and update the reports session |
| B11 / [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293) | Additive projection | Retrying after cursor failure counts each event once |
| B03 / [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285) | Diagnostic journal guarding authoritative commit | A completed append survives rotation and the real recovery gate remains blocked |

On the starting main revision these defects were unfixed: exactly these probes used strict issue-specific xfail markers with dedicated invariant exception types, and `--runxfail` exposed the actual defects. Setup errors, timeouts and unrelated exceptions fail normally. Positive controls pass without the injected failure/interleaving. When a linked production fix lands, remove the corresponding marker: an unexpected pass fails CI. If the fix changes the seam, adapt the schedule to its synchronization contract while preserving the original failed invariant and causal evidence. All three defects are now fixed, so no probe carries a marker and each runs as an ordinary regression. B09 and B11 run their original scenarios unchanged. B03 was adapted: when the compactor holds the outbox lock at the rotation seam, a real append from another thread must wait for it, and an unserialized seam still reproduces the lost append. Do not add blanket xfail markers or accept setup errors as known defects.

## Limits

This profile does not certify Cloudflare service behavior, HTTP retries, JSON numeric conversion, production schema alignment, transport timing or the full D1AccessPort buffering/recovery policies. SQLite is only the SQL engine behind request boundaries. There is no cross-database transaction. Live D1 contract checks and backup/restore rehearsals remain separate work.
