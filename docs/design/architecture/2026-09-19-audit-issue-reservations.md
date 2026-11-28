# 2026-09-19 audit issues and record reservations

This registry originally reserved 14 defect records (five P1, nine P2) and five improvement proposals. It is a historical allocation index: each linked BFR or ADR is the source of truth for that record's current status, and this registry makes no assertion about linked issue state or that every reserved record remains Open or Proposed.

| Audit item | Reserved record | Issue | Scope |
| --- | --- | --- | --- |
| B01 | [BFR-037](../_archive/BFR-037-Readonly-Config-Secret-Exposure/BFR-037-readonly-config-secret-exposure.md) | [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283) | redact all sensitive fields from readonly configuration responses |
| B02 | [BFR-038](../BFR-038-Weekly-Dry-Run-Propagation/BFR-038-weekly-dry-run-propagation.md) | [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284) | preserve WeeklyDedup dry-run intent in the child migration |
| B03 | [BFR-039](../_archive/BFR-039-Recovery-Compaction-Append-Loss/BFR-039-recovery-compaction-append-loss.md) | [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285) | prevent recovery compaction from losing concurrent appends |
| B04 | [BFR-040](../BFR-040-Purge-Deselected-Present-Files/BFR-040-purge-deselected-present-files.md) | [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286) | preserve present deselected files during missing-files purge |
| B05 | [BFR-041](../_archive/BFR-041-Rust-UTF8-Prefix-Panic/BFR-041-rust-utf8-prefix-panic.md) | [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287) | avoid native panics when UTF-8 crosses prefix boundaries |
| B06 | [BFR-042](../_archive/BFR-042-CI-Semantic-String-Selection/BFR-042-ci-semantic-string-selection.md) | [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288) | include semantic string changes in affected-test selection |
| B07 | [BFR-043](../_archive/BFR-043-Reconcile-Adhoc-QB-Coverage/BFR-043-reconcile-adhoc-qb-coverage.md) | [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289) | include ad hoc qB before inferring absent downloads |
| B08 | [BFR-044](../_archive/BFR-044-API-Override-CLI-Propagation/BFR-044-api-override-cli-propagation.md) | [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290) | propagate saved configuration overrides to launched CLI jobs |
| B09 | [BFR-045](../BFR-045-Drop-Pending-Database-Routing/BFR-045-drop-pending-database-routing.md) | [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291) | delete pending history from the history database on session commit |
| B10 | [BFR-046](../BFR-046-Docker-Reports-Persistence/BFR-046-docker-reports-persistence.md) | [#292](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/292) | persist canonical reports paths in deployment examples |
| B11 | [BFR-047](../_archive/BFR-047-Event-Summary-Retry-Idempotency/BFR-047-event-summary-retry-idempotency.md) | [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293) | make summary projection retries idempotent after cursor failure |
| B12 | [BFR-048](../_archive/BFR-048-CI-Declarative-Asset-Triggers/BFR-048-ci-declarative-asset-triggers.md) | [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294) | trigger regression tests for declarative asset changes |
| B13 | [BFR-049](../_archive/BFR-049-Git-Failure-Result-Propagation/BFR-049-git-failure-result-propagation.md) | [#295](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/295) | propagate Git helper failure through the result adapter |
| B14 | [BFR-050](../BFR-050-Sentinel-Exit-Code-Capture/BFR-050-sentinel-exit-code-capture.md) | [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296) | capture Sentinel exit codes before errexit aborts the step |
| E01 | [ADR-058](../ADR-058-Production-Storage-Test-Profile/ADR-058-production-storage-test-profile.md) | [#297](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/297) | design a production storage semantics test profile |
| E02 | [ADR-059](../ADR-059-Native-Parser-Property-Corpus/ADR-059-native-parser-property-corpus.md) | [#298](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/298) | add a native Unicode and property-based parser corpus |
| N01 | [ADR-060](../ADR-060-Draft-Rule-Impact-Comparison/ADR-060-draft-rule-impact-comparison.md) | [#299](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/299) | compare unsaved draft rule impact against retained metadata |
| N02 | [ADR-061](../ADR-061-Consumer-Config-Job-Snapshots/ADR-061-consumer-config-job-snapshots.md) | [#300](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/300) | expose consumer provenance and immutable redacted job snapshots |
| N03 | [ADR-062](../ADR-062-D1-Backup-Restore-Rehearsal/ADR-062-d1-backup-restore-rehearsal.md) | [#301](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/301) | add disposable D1 backup restore rehearsals |

Allocation was checked against remote main, archived documents, all existing issues, open PRs and all five remote branches. At allocation time, previous maxima were BFR-036 and ADR-057; main matched audit commit `2e4c96718017474d64c957466afec57fd716d32c`. The GitHub issues and paired records reserve these numbers. Publishing the reservation records does not resolve the defects or accept the proposed designs.

[中文](2026-09-19-audit-issue-reservations.zh.md)
