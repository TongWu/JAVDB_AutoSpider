# BFR-049：Git helper 失败被适配器报告为成功

**状态：** Fixed
**日期：** 2026-09-21
**严重性：** Medium (P2)
**审计项：** B13
**影响范围：** `javdb/workflow/git_side_effects.py`、`javdb/integrations/qb/uploader/service.py`、`javdb/integrations/pikpak/bridge/service.py`
**跟踪 Issue：** [#295](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/295)
**英文版本：** [English](BFR-049-git-failure-result-propagation.md)

## 症状

在 Git 凭据存在时，若 `git_commit_and_push()` 正常返回但返回值为 `False`，
`commit_workflow_outputs()` 仍会给出
`GitCommitResult(committed=True, skipped_reason=None, error=None)`。因此调用方
无法区分 Git 发布失败和成功。隔离复现只模拟了 helper 的返回值，未执行 Git 写入、
使用凭据或访问网络。

## 根因

`javdb.infra.git_helper.git_commit_and_push()` 的布尔结果契约是：它捕获操作性
失败、写入日志并返回 `False`。工作流包装器被标注为返回 `None`，且丢弃了这个布尔值；
适配器只将抛出的异常认作失败，对任何未抛异常的调用无条件构造成功结果。qB uploader
和 PikPak bridge 调用适配器后也没有保留结构化结果，因此无法在本地报告失败信号。

## 修复

- 让 `_git_commit_and_push()` 保留 helper 的 `bool` 返回值，并明确适配器契约：`True`
  返回 `committed=True`；`False` 返回 `committed=False`、`skipped_reason=None`，以及
  可操作且稳定的错误 `git-commit-and-push-failed`。
- 保持既有的凭据门禁（`missing-credentials`）和意外异常结果（`error=str(exc)`）。
  helper 原有日志不变。
- qB uploader 与 PikPak bridge 现在保留适配器结果，并在其中带有 error 时记录 warning。
  未新增重试、Git 命令或状态写入；Git 失败可见，但既有的运行结果语义不变。
- 新增 helper 返回 `False` 的回归测试，并保留成功、凭据跳过、抛出异常的覆盖。qB
  直接调用端测试现断言结构化失败会以 warning 报告。

## 副作用

本修复只改变结果传播和调用方可观测性。若 helper 在本地 commit 后失败，该本地 commit
仍可能保留，与修复前一致；本记录不会仅凭 helper 的布尔结果推断本地或远端发布已成功。

## 验证

新增回归在未修改的适配器上先失败：helper 的 `False` 被产出为
`committed=True, error=None`。修复后执行
`pytest tests/unit/test_workflow_git_side_effects.py tests/unit/test_uploader_acquisition_queued.py tests/unit/test_adr036_p2_emit_torrent_queued.py tests/unit/test_pikpak_bridge.py -q`
通过：45 passed。

## 后续工作

- [x] 在工作流适配器中保留 helper 的布尔结果。
- [x] 覆盖 helper 成功、`False`、凭据跳过和抛出异常。
- [x] 在两个受影响的集成调用端呈现适配器错误，且不增加重试或 Git 写入。
- [x] 修复 PR：[#308](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/308)。
