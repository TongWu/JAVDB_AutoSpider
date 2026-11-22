# BFR-052：生产全链路审计——NULL 磁链历史行及其他资料丢失路径

**状态**：Open
**日期**：2026-11-22
**严重度**：Critical
**影响范围**：`javdb/storage/history_manager.py`、`javdb/pipeline/subscription_monitor.py`、`javdb/storage/repos/acquisition_outcome_repo.py`、`javdb/integrations/pikpak/bridge/service.py`、`javdb/storage/rollback/core.py`、`apps/cli/db/commit_session.py`、`javdb/migrations/tools/align_inventory_with_moviehistory.py`
**相关**：[BFR-051](../BFR-051-JavDB-Redesign-Silent-Zero-Output/BFR-051-javdb-redesign-silent-zero-output.zh.md)

---

## 现象

BFR-051 之后，我们对整条生产链路按同类 bug 做了一次审计。覆盖范围：

- 登录、索引/详情解析、选片；
- spider 与 rclone 去重、磁链提取、qB 上传；
- PikPak bridge、rclone/qB 维护、session 提交与回滚。

审计方式：每个子系统一个 finder，每个发现由两个独立验证者尝试反驳。

- **结果**：26 个一致成立，4 个有分歧，完整性审查补充 1 个，5 个被驳回。
- **最严重的问题已经发生在 D1 中**：2026-11-22 时，`TorrentHistory` 共 59,043 行，其中 **5,424 行 `MagnetUri IS NULL`**，涉及 5,422 部影片，最早出现于 2026-05。
  - 这些行全部是 `hacked_no_subtitle`（0,0）或 `no_subtitle`（0,1）。
  - 约 4,530 行在创建时就是 NULL（"phantom" 行）。
  - 其余行在创建后被更新过。其中一部分是被后续运行覆盖成 NULL 的真实行，但无法证明原值，所以保持原样。

## 根因

### NULL 磁链行（正在发生的 bug）

`save_parsed_movie_to_history` 仍保留 CSV 时代的补全逻辑：在每个家族（破解、有码）中，如果有字幕版本不是新增的，就用 `magnet_links.get(..., '')` 补上无字幕版本。

暂存循环只跳过 `None`，所以 `''` 会被暂存，提交时再变成 `MagnetUri NULL`。

- **Phantom 行**：首次只选到 `subtitle` 的影片，会多出一条 `hacked_no_subtitle` 行。`get_missing_torrent_types` 会把这个分类当作已拥有，之后出现的破解无字版本就永远不会被下载。
- **覆盖**：已有真实 `no_subtitle` 行的影片，之后新增 `hacked_subtitle` 时，原有的真实磁链、`Size`、`FileCount`、`ResolutionType` 会被改写成 NULL 或空值。重下载升级的大小比较从此永久跳过这个分类。

由于没有任何地方校验 NULL 磁链，所有运行都显示绿色。

### 其他已验证的资料丢失路径

| 编号 | 位置 | 丢失什么 |
| --- | --- | --- |
| B | `javdb/pipeline/subscription_monitor.py` | SubscriptionMonitor 定时任务提交了 spider 的 pending history，但从未上传 qB。关注演员的影片被记为已下载，Daily 永远不会再选它们。 |
| C | `acquisition_outcome_repo.py` 中的 `has_accepted_since` | 替代种子只要在 qB 里排队，就允许 dedup 删除旧片。替代种子随后卡住时，库里就一份也不剩。 |
| D | `pikpak/bridge/service.py` | PikPak 一接受离线任务，就删除 qB 种子和已下载的部分文件，从不检查任务的 phase。 |
| E | `rollback/core.py` 中的 `_resolve_target_sessions` | 按 run-started-at 时间窗口兜底查找时没有按 RunId 过滤，cleanup-on-failure 可能回滚并发 run 正在进行的 session。 |
| F | `apps/cli/db/commit_session.py` | 预读状态遇到 D1 瞬时错误时退化为 `audit`，session 被标记为 committed，pending 行却没有排空。 |
| G | `align_inventory_with_moviehistory.py` | 即使 qB 一个替代种子都没收下，alignment 仍然执行删除。 |
| H | `rclone/manager/service.py`（验证有分歧） | 库存 dedup 删除落选副本前，从不检查保留的副本里有没有内容。 |

## 修复

- **NULL 磁链行**：
  - `save_parsed_movie_to_history` 跳过所有磁链为空的分类（`if not magnet: continue`）。
  - 在 `tests/unit/test_history_manager.py` 加了两个回归测试：不产生 phantom 行；已有磁链不会被清空。
- **D1 数据修复**（修复合并后执行一次）：**只删除 phantom 行**。
  - 同时满足以下四条的行才会被删除：
    - 创建时为 NULL；
    - 之后从未更新；
    - 所有已提交报告里都没有；
    - `SessionId` 是应用 session 格式（`YYYYMMDDTHHMMSS.ffffffZ-…`）。
  - 没有应用 session id 的行一律保留，包括 v5→v6 迁移产生的行和旧的 snowflake id。
  - **其余 NULL 行全部保持原样。** 报告记录无法证明 qB 当时收下了该磁链，所以被覆盖的行不从 `ReportTorrents` 恢复。
  - 这些行和现在一样，仍把对应分类记为已拥有。只是它们的 `Size`、`FileCount`、`ResolutionType` 仍为空，所以重下载升级的大小比较会继续跳过它们。
- **B–H**：仍是待办，在 Follow-Up 中跟踪，将分别用独立 PR 落地。

## 副作用

- 影片提交后的 `TorrentHistory` 行数可能比以前少。这是预期行为：history 现在只记录真正选中的分类。
- 删除 phantom 行后，对应分类会重新变为"缺失"。仍带今日/昨日徽章的影片，可能补选到此前被错误拒绝的破解无字或无字版本。

## 后续

- [x] A：不再暂存空磁链分类
- [ ] A：修复 D1（删除 phantom 行）
- [ ] B：SubscriptionMonitor 先上传 qB，再提交 history
- [ ] C：替代种子下载完成或入库后，dedup 才删除旧片
- [ ] D：PikPak 任务完成前，PikPak bridge 保留 qB 副本
- [ ] E：回滚的时间窗口兜底按 RunId 过滤
- [ ] F：commit_session 预读状态失败时按失败处理
- [ ] G：alignment 只删除 qB 已收下替代种子的番号
- [ ] H：库存 dedup 保留的副本必须有内容
- [ ] P1 静默失败项（run 显示绿色但实际什么都没做）：
  - 索引校验器的"内容结束"启发式判断；
  - 选片结果为 0 时没有保护；
  - 索引页/详情页失败不影响退出码；
  - 并行模式下的 ad-hoc 登录；
  - PikPak 退出码恒为 0；
  - 设置了 `continue-on-error` 的 dedup/file filter 步骤；
  - qB 种子列表读取失败时 file filter 仍报成功；
  - 内容过滤掩盖了解析器回归。
- [ ] P2 项：
  - yesterday 跳过判断的截止日期；
  - file filter 取消勾选种子的全部文件；
  - Reconcile 漏扫顶级分类；
  - Rust 分类器丢弃 resolution 和 file_count；
  - 审计报告中的其余项。
