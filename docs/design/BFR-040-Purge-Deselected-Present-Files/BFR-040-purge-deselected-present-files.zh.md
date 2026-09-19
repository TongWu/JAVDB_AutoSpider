# BFR-040：清理误删已下载但取消选择的文件

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** High (P1)
**审计项：** B04
**影响位置：** [javdb/integrations/qb/purge_missing_files.py:60](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/integrations/qb/purge_missing_files.py#L60)
**跟踪 Issue：** [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286)
**英文版本：** [English](BFR-040-purge-deselected-present-files.md)

## 症状

清理逻辑忽略 priority=0 文件，导致已存在的 7 GiB 文件不计入保留判断。真实服务在模拟 qB 场景中发出 delete_files=True；未删除真实文件。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
