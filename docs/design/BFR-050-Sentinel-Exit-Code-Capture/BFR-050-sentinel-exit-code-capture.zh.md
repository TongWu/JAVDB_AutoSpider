# BFR-050：Sentinel 提前退出导致状态码未分类

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B14
**影响位置：** [.github/workflows/SiteContractSentinel.yml:99](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/SiteContractSentinel.yml#L99)
**跟踪 Issue：** [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296)
**英文版本：** [English](BFR-050-sentinel-exit-code-capture.md)

## 症状

在 GitHub 等效 bash -e 环境中，canary 返回 4 后，shell 在读取 PIPESTATUS 和写出 exit_code 前退出。提取的真实 shell 与无副作用 stub 复现此行为；并不撤销此前已写入的 incident。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
