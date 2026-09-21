# BFR-050：Sentinel 提前退出导致状态码未分类

**状态：** Fixed
**日期：** 2026-09-19
**修复日期：** 2026-09-21
**严重性：** Medium (P2)
**审计项：** B14
**影响位置：** [.github/workflows/SiteContractSentinel.yml:99](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/SiteContractSentinel.yml#L99)
**跟踪 Issue：** [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296)
**英文版本：** [English](BFR-050-sentinel-exit-code-capture.md)

## 症状

在 GitHub 等效 ``bash -e -o pipefail`` 环境中，无副作用 canary stub 返回
4 后，shell 会在写出 ``exit_code`` 前退出。代码 3 和其他意外非零代码也
同样会留下空输出，尽管它们应在暴露诊断输出后才失败；此控制流缺陷不会撤销
此前已经完成的 incident 写入。

## 根因

运行块启用了 ``pipefail``，却只依赖「不要使用 ``set -e``」的注释。
未显式指定 shell 时，GitHub 仍会应用 ``bash -e``；因此非零管道状态会在
``CODE=${PIPESTATUS[0]}``、输出写入和显式分类前触发继承的 ``errexit``。

## 修复

工作流现在仅在 Sentinel 管道周围使用 ``set +e``，捕获两个 ``PIPESTATUS``
值后立即恢复 ``set -e``，并在分类前写出 Sentinel 代码。即使 Sentinel 代码
本可被接受，只要 ``tee`` 非零就会以明确的日志写入诊断失败；分类器仍将
Sentinel 0 视为干净、4 视为已记录的关键 drift，3 和任何意外代码仍会失败。
可执行的 pytest 回归测试会提取真实 YAML 步骤，在 ``bash -e -o pipefail`` 下
使用无副作用 stub，覆盖 Sentinel 0、4、3、1、7，以及已接受的 0 和 4 对应的
日志写入失败。

## 副作用

Canary 调用和 incident 语义未变：真实 CLI 仍接收 ``--canary --json --run-id``
及 ``--attempt``。调度也保持仅手动触发，未恢复 ``schedule`` 触发器。

## 后续工作

- [x] 按 [#296](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/296) 实施并验证限定范围内的修复。
- [x] 将双语占位文档补全为根因与修复记录，并将状态更新为 Fixed。
- [x] **修复 PR：** [PR #303](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/303)。
