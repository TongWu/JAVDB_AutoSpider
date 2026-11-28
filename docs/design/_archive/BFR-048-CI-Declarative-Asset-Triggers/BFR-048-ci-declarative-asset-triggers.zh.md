# BFR-048：声明式资产变更未触发回归测试

**状态：** Fixed — [修复 PR #312](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/312)
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B12
**影响位置：** [.github/workflows/unit-tests.yml:20](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/unit-tests.yml#L20)
**跟踪 Issue：** [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294)
**英文版本：** [English](BFR-048-ci-declarative-asset-triggers.md)

## 症状

静态触发条件核对发现单独修改 D1 SQL、多数 workflow/action YAML 或 .gitattributes 不会启动单元测试 workflow。下游测试选择器无法补救未启动的流程；未验证托管运行记录。

## 根因

单元测试 workflow 对 `push` 和 `pull_request` 都使用正向 `paths`
白名单，但仅列出了部分 action 和 `unit-tests.yml`。因此单独修改 D1
migration、其他 workflow、其他 composite action 或 `.gitattributes` 时，
workflow 根本不会被准入。既有 impact selector 中的 D1 规则和
`.gitattributes` 契约守卫只会在流程已准入后运行，无法补救被跳过的
workflow。

## 修复

提交 `86ac6177343fff3976a55cd270a72e06de630c57` 将
`javdb/migrations/d1/**`、`.github/workflows/**`、`.github/actions/**`
和 `.gitattributes` 加入两个 workflow 准入列表。该提交将既有全量测试
selector 守卫扩展到所有 workflow 与 composite-action 定义；D1 migration
继续使用既有的定向 D1/migration 回归测试，`.gitattributes` 继续使用其
轻量契约守卫。

## 验证

`tests/unit/test_select_tests.py` 现会解析真实 workflow 路径过滤器，断言
D1 migration 对 `push` 和 `pull_request` 均被准入，并锁定这两个事件路径
列表应相同的策略。其准入 oracle 在为四类资产各自独立的代表路径调用真实
selector 前，应用本项所需的 GitHub 全路径 `*`/`**` 语义与按顺序的负模式
语义。聚焦回归加上既有高风险守卫运行结果为 `7 passed, 25 deselected`；
PyYAML 成功解析 workflow，且 `push` 与 `pull_request` 过滤器一致。排除
未修改 `PYTEST_TARGETS` shell 行中既有的 `SC2086` 后，actionlint 通过。

## 副作用

仅修改 workflow 或 composite action 时现在会保守地运行完整 Python
测试套件。仅修改 D1 migration 时继续选择既有 D1/migration 覆盖，
`.gitattributes` 修改继续运行其契约守卫，而无关的纯文档修改仍不在
准入列表中。未改变运行时、CLI、配置或 workflow-dispatch 输入。

## 后续工作

- [x] 修复 PR：[#312](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/312)（Fixes [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294)）。
