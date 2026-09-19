# BFR-049：Git helper 失败被适配器报告为成功

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B13
**影响位置：** [javdb/workflow/git_side_effects.py:37](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/workflow/git_side_effects.py#L37)
**跟踪 Issue：** [#295](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/295)
**英文版本：** [English](BFR-049-git-failure-result-propagation.md)

## 症状

真实适配器丢弃 Git helper 的 False 返回值，仍报告 committed=True、error=None。隔离复现仅模拟 helper 返回值，未进行 Git 写入；底层日志仍可能记录错误。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#295](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/295) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
