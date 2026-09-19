# BFR-048：声明式资产变更未触发回归测试

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B12
**影响位置：** [.github/workflows/unit-tests.yml:20](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/unit-tests.yml#L20)
**跟踪 Issue：** [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294)
**英文版本：** [English](BFR-048-ci-declarative-asset-triggers.md)

## 症状

静态触发条件核对发现单独修改 D1 SQL、多数 workflow/action YAML 或 .gitattributes 不会启动单元测试 workflow。下游测试选择器无法补救未启动的流程；未验证托管运行记录。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
