# 2026-09-19 审计 Issue 与编号预留

本清单最初预留 14 个缺陷记录（5 个 P1、9 个 P2）和 5 个改进提案。这是历史分配索引：每个链接的 BFR 或 ADR 是该记录当前状态的唯一依据；本清单不对关联 Issue 状态作出断言，也不表示所有预留记录仍为 Open 或 Proposed。

| 审计项 | 预留记录 | Issue | 内容 |
| --- | --- | --- | --- |
| B01 | [BFR-037](../_archive/BFR-037-Readonly-Config-Secret-Exposure/BFR-037-readonly-config-secret-exposure.zh.md) | [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283) | 只读配置接口泄露敏感字段 |
| B02 | [BFR-038](../BFR-038-Weekly-Dry-Run-Propagation/BFR-038-weekly-dry-run-propagation.zh.md) | [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284) | WeeklyDedup 未向子迁移传递 dry-run |
| B03 | [BFR-039](../_archive/BFR-039-Recovery-Compaction-Append-Loss/BFR-039-recovery-compaction-append-loss.zh.md) | [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285) | 恢复日志压缩丢失并发追加事件 |
| B04 | [BFR-040](../BFR-040-Purge-Deselected-Present-Files/BFR-040-purge-deselected-present-files.zh.md) | [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286) | 清理误删已下载但取消选择的文件 |
| B05 | [BFR-041](../_archive/BFR-041-Rust-UTF8-Prefix-Panic/BFR-041-rust-utf8-prefix-panic.zh.md) | [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287) | Rust UTF-8 字节截断触发 panic |
| B06 | [BFR-042](../_archive/BFR-042-CI-Semantic-String-Selection/BFR-042-ci-semantic-string-selection.zh.md) | [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288) | 测试选择器忽略有行为含义的字符串变更 |
| B07 | [BFR-043](../_archive/BFR-043-Reconcile-Adhoc-QB-Coverage/BFR-043-reconcile-adhoc-qb-coverage.zh.md) | [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289) | 对账遗漏 ad hoc qB 实例 |
| B08 | [BFR-044](../_archive/BFR-044-API-Override-CLI-Propagation/BFR-044-api-override-cli-propagation.zh.md) | [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290) | API 保存的配置覆盖未传递给 CLI 子进程 |
| B09 | [BFR-045](../BFR-045-Drop-Pending-Database-Routing/BFR-045-drop-pending-database-routing.zh.md) | [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291) | drop_pending 访问错误的逻辑数据库 |
| B10 | [BFR-046](../BFR-046-Docker-Reports-Persistence/BFR-046-docker-reports-persistence.zh.md) | [#292](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/292) | Docker 未持久化规范 reports 路径 |
| B11 | [BFR-047](../_archive/BFR-047-Event-Summary-Retry-Idempotency/BFR-047-event-summary-retry-idempotency.zh.md) | [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293) | 事件摘要重试导致重复计数 |
| B12 | [BFR-048](../_archive/BFR-048-CI-Declarative-Asset-Triggers/BFR-048-ci-declarative-asset-triggers.zh.md) | [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294) | 声明式资产变更未触发回归测试 |
| B13 | [BFR-049](../_archive/BFR-049-Git-Failure-Result-Propagation/BFR-049-git-failure-result-propagation.zh.md) | [#295](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/295) | Git helper 失败被适配器报告为成功 |
| B14 | [BFR-050](../BFR-050-Sentinel-Exit-Code-Capture/BFR-050-sentinel-exit-code-capture.zh.md) | [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296) | Sentinel 提前退出导致状态码未分类 |
| E01 | [ADR-058](../ADR-058-Production-Storage-Test-Profile/ADR-058-production-storage-test-profile.zh.md) | [#297](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/297) | 贴近生产存储语义的测试配置 |
| E02 | [ADR-059](../ADR-059-Native-Parser-Property-Corpus/ADR-059-native-parser-property-corpus.zh.md) | [#298](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/298) | 原生解析器 Unicode 与属性测试语料 |
| N01 | [ADR-060](../ADR-060-Draft-Rule-Impact-Comparison/ADR-060-draft-rule-impact-comparison.zh.md) | [#299](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/299) | 未保存规则的离线影响对比 |
| N02 | [ADR-061](../ADR-061-Consumer-Config-Job-Snapshots/ADR-061-consumer-config-job-snapshots.zh.md) | [#300](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/300) | 按使用方追踪配置来源并保留任务快照 |
| N03 | [ADR-062](../ADR-062-D1-Backup-Restore-Rehearsal/ADR-062-d1-backup-restore-rehearsal.zh.md) | [#301](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/301) | D1 备份恢复演练 |

编号核对覆盖远端 main、归档文档、全部现有 Issue、开放 PR 与五个远端分支。分配编号时，最高编号为 BFR-036、ADR-057，远端 main 与审计提交一致：`2e4c96718017474d64c957466afec57fd716d32c`。GitHub Issue 与双语记录共同预留这些编号。发布预留记录不代表缺陷已修复或提议的设计已接受。

[English](2026-09-19-audit-issue-reservations.md)
