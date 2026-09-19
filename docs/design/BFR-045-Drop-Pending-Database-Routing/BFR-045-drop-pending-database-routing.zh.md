# BFR-045：drop_pending 访问错误的逻辑数据库

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B09
**影响位置：** [javdb/storage/sessions/commit.py:214](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/storage/sessions/commit.py#L214)
**跟踪 Issue：** [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291)
**英文版本：** [English](BFR-045-drop-pending-database-routing.md)

## 症状

drop_pending 打开 reports 数据库删除属于 history 的 Pending 表。分离物理数据库的隔离复现报 no such table 并留下暂存行；把三个逻辑库合并为单文件的测试 fixture 掩盖了错误。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
