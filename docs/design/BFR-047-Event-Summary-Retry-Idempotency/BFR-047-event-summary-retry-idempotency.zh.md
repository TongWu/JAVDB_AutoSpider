# BFR-047：事件摘要重试导致重复计数

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B11
**影响位置：** [javdb/pipeline/events/consumer.py:23](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/pipeline/events/consumer.py#L23)
**跟踪 Issue：** [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293)
**英文版本：** [English](BFR-047-event-summary-retry-idempotency.md)

## 症状

事件摘要增量已持久化、游标推进失败后，重试会重复累计同一事件。使用真实 repository 和自动提交 SQLite 模拟 D1 请求边界，单事件计数从 1 变为 2；影响为附加摘要而非权威历史。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
