# BFR-038：WeeklyDedup 向子迁移保留 dry-run 意图

**状态：** Fixed
**日期：** 2026-09-19
**修复日期：** 2026-09-21
**严重性：** High (P1)
**审计项：** B02
**影响位置：** `.github/workflows/WeeklyDedup.yml` 的可复用 `align-inventory-history` 调用
**跟踪 Issue：** [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284)
**英文版本：** [English](BFR-038-weekly-dry-run-propagation.md)

## 症状

手动触发 `WeeklyDedup` 并使用默认 `dry_run=true` 时，去重任务完成后会以 `dry_run=false` 及伪造的 `I-UNDERSTAND` 确认调用 `Migration.yml`。子流程默认将 `align_enqueue_qb` 设为 true，生成的对齐 argv 不含 `--dry-run` 而包含 `--align-enqueue-qb`。诊断与修复期间均未执行生产运行；`align_execute_delete` 始终为 false。

## 根因

父流程的可复用工作流调用硬编码了 `dry_run: false` 和 `confirm_production: 'I-UNDERSTAND'`，没有保留手动分发的输入。它还遗漏了 `align_enqueue_qb`，从而继承 Migration 的 true 默认值。这是关键安全问题：对齐实现中的 qB 入队分支独立由 `--align-enqueue-qb` 控制；仅传递 `--dry-run` 仍会让外部 qB 副作用处于启用状态。

## 修复

父流程现在按事件类型解析可复用子流程输入：

- 手动预览传递 `dry_run=true`，不传递确认，并显式设定 `align_enqueue_qb=false`。
- 手动真实执行传递操作员提供的确认，且仅在 `dry_run=false` 时保留 qB 入队；现有父流程保护仍会拒绝缺失或不正确的确认。
- 计划执行仍是有意的真实操作。它传递 `dry_run=false`、启用 qB 入队，并使用工作流自身提供的确认，因为计划事件没有操作员输入。

`tests/unit/test_workflow_weekly_dedup_dry_run.py` 会加载父、子工作流，检查子流程 `workflow_call` 默认值，解析每种事件场景，并在将 `python3` 替换为 argv 打印器后执行仓库中的子流程 argv 构造 shell。预览断言要求存在 `--dry-run` 且禁止 `--align-enqueue-qb`；两种真实场景要求相反结果。

## 副作用

手动预览仍会生成既有的非变更性去重扫描/报告输出，并且现在只以不入队的预览方式运行对齐。计划运行及经过手动确认的真实运行保留原有真实对齐与 qB 升级入队语义。未修改 `Migration.yml`：其可复用默认值仍供其他调用方使用，而本调用方会针对预览显式覆盖不安全的组合。

## 后续工作

- [x] 实施并验证 [#284](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/284) 跟踪的限定修复。
- [x] 以完成后的根因与修复记录替换双语预留文档。
- [x] **修复 PR：** [#302](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/302)。
