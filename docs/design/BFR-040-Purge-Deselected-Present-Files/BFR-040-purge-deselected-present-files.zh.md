# BFR-040：清理误删已下载但取消选择的文件

**状态：** Fixed
**日期：** 2026-09-21
**严重性：** High (P1)
**审计项：** B04
**影响位置：** `javdb/integrations/qb/purge_missing_files.py`
**跟踪 Issue：** [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286)
**英文版本：** [English](BFR-040-purge-deselected-present-files.md)

## 症状

在审计基线 `2e4c96718017474d64c957466afec57fd716d32c` 上，一个已完整存在的 7 GiB `priority=0` 文件和一个不存在的 1 GiB 文件会被判定为存在 0 字节。正常 stop 与 recheck 后，清理逻辑因此可能对一个 8 GiB 种子调用 `delete_torrents(..., delete_files=True)`。复现使用隔离的假 qB 服务；没有接触线上 qB 或真实文件。

## 根因

`decide_delete_files()` 在读取重检后的 `progress` 前，跳过了所有 `(f.get("priority") or 0) == 0` 的文件。下载选择不是物理存在性的证据：文件可能先下载、后取消选择，而缺失的 `priority` 也被静默地当成零。`size` 与 `progress` 的同类 `or 0` 默认值还会把不完整或畸形证据变成不安全的「不存在」结论。

## 修复

清理逻辑现在只根据每个重检文件有限且非负的 `size` 与位于 `[0, 1]` 的有限 `progress` 判断存在性，完全不依赖 priority。当文件列表为空、行或必填字段畸形、或总大小/阈值证据无效时，逻辑会安全地保留种子；因此完整或部分存在的大型已取消选择文件会阻止 `delete_files=True`，而重检确认不存在的已取消选择文件保持原有行为。已加入针对这些情形的纯决策和假服务回归测试，并更新配对 CLI 参考文档来说明该契约。

## 副作用

龄期保护、stop → recheck 流程与 dry-run 语义均未改变：dry-run 仍会 stop 和 recheck，但绝不会调用删除。qB API payload 更不确定时会保守地保持停止状态，而不会删除文件。

## 后续工作

- [x] 实施并验证 [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286) 跟踪的限定修复。
- [x] **修复 PR：** [#304](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/304)。
