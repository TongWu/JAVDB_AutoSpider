# BFR-043：对账遗漏 ad hoc qB 实例

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B07
**影响位置：** [javdb/ops/reconcile/service.py:160](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/ops/reconcile/service.py#L160)
**跟踪 Issue：** [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289)
**英文版本：** [English](BFR-043-reconcile-adhoc-qb-coverage.md)

## 症状

对账把全部活跃 AcquisitionOutcome 与主 qB 的单一快照比较，未读取独立 ad hoc 实例。模拟的 ad hoc 下载超过缺失阈值后被标记 failed，且 errors 为空；未查询真实 qB。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
