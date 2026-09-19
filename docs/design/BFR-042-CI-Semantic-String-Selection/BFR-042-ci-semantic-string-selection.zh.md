# BFR-042：测试选择器忽略有行为含义的字符串变更

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B06
**影响位置：** [scripts/ci/select_tests.py:358](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/scripts/ci/select_tests.py#L358)
**跟踪 Issue：** [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288)
**英文版本：** [English](BFR-042-ci-semantic-string-selection.md)

## 症状

将全部字符串 AST 常量归一化会隐藏状态比较、SQL、正则等语义变化。隔离复现中，真实选择器漏选导入被修改模块的回归测试，仅选择两个固定契约测试。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
