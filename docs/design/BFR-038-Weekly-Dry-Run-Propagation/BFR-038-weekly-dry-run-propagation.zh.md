# BFR-038：WeeklyDedup 未向子迁移传递 dry-run

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** High (P1)
**审计项：** B02
**影响位置：** [.github/workflows/WeeklyDedup.yml:398](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/WeeklyDedup.yml#L398)
**跟踪 Issue：** [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284)
**英文版本：** [English](BFR-038-weekly-dry-run-propagation.md)

## 症状

父流程 dry_run=true 被子迁移调用覆盖为 false，并附带自动填入的生产确认。提取的真实 shell 生成包含 --align-enqueue-qb 且不含 --dry-run 的命令；未运行实际迁移，默认仍不启用 rclone 删除。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
