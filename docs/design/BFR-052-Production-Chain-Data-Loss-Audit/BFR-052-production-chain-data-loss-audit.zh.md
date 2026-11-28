# BFR-052：生产全链路审计——NULL 磁链历史行及其他资料丢失路径

**状态**：Fixed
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
- **D1 修复结果**（2026-11-22，#343 合并后）：删除了 4,529 行 phantom 行，剩余 895 行 NULL 行按规则保留。
- **B — SubscriptionMonitor**（`javdb/pipeline/subscription_monitor.py`、`SubscriptionMonitor.yml`）：
  - 每个演员的 spider CSV 先经 `apps.cli.qb.uploader --mode adhoc --session-id …` 上传，再执行 `commit_spider_session`，这样被拒绝的磁链会先被撤销暂存。
  - 上传失败时回滚该 session，run 以失败结束。
- **C — dedup 删除门槛**（`acquisition_outcome_repo.has_completed_since`、`rclone/manager/service.py`）：
  - spider 记录的替代种子必须**下载完成**，才允许删除旧片。之前除 `failed` 外的任何状态都算数，也就是仅排队就够了。
  - 单凭 `in_library` 不再算数，因为每小时的入库判定只按番号提升状态，用到的正是即将被替换的旧文件夹。
  - 被挂起的记录每次运行都会重新检查。
- **D — PikPak bridge**（`pikpak/bridge/service.py`）：
  - 检查返回的任务 phase。`ERROR` 时不动 qB。
  - 已接受的任务记为 PikpakHistory `submitted`，任务 id 和提交时间写在 `ErrorMessage` 里，因此不用改表结构。qB 种子改为**暂停**，不再删除。
  - 之后每次运行都轮询 `offline_list`：
    - `COMPLETE`：删除 qB 副本，记为 `success`。AcquisitionOutcome **不**标为 `completed`（用户决定：只存在于 PikPak 的副本不算入库），所以待执行的 dedup 删除要等替换副本出现在 rclone 库存中、并在远端确认后才放行。
    - `ERROR`、任务已消失，或提交 7 天后仍未完成：恢复 qB 种子，记为 `failed`。最新一行为这种 7 天超期的种子不会再被 offload，而是留在 qB 中（`load_expired_pikpak_hashes`）；但若超期记录时没有确认的 pending/running phase（任务列表无法读取即 `phase=unknown`，或 phase 为空），该种子还会再提交一次。
  - 所有失败路径都会恢复种子。如果恢复失败，不写终态 `failed`，下次运行会重试。
  - 已提交的种子按哈希查询，即使暂停后不在 qB 的 `downloading` 过滤结果里，也仍会被检查。
  - `submitted` 记录写入时不带 `SessionId`，所以 session 回滚会保留它。回滚无法撤销 PikPak 任务和暂停操作；没有这条记录，暂停的种子之后的每次扫描都找不到。
  - 历史记录写入失败（包括 CSV）按写入失败处理：种子会被恢复，而不是让异常中止整个批次。
- **E — 回滚时间窗口兜底**（`rollback/core.py`）：隐式的 `--run-started-at` 兜底只保留本 RunId 与 attempt 的 session；没有 RunId 的 session 会被跳过（见后续）。`--include-orphaned` 保持原有的不过滤含义。
- **F — commit 预读状态**（`lifecycle_helpers.SessionPreState.read_failed`、`apps/cli/db/commit_session.py`）：状态读取失败按 commit 失败处理（非零退出、不做状态迁移）。不再退化为已废弃、会跳过排空的 `audit` 模式。
- **G — alignment 删除**（`align_inventory_with_moviehistory.py`）：
  - `--execute-delete` 必须配合 `--enqueue-qb`。
  - 只保留 qB 已收下替代种子的番号，它们的删除改为**登记**成待处理的 DedupRecords，不再当场执行。
  - 每个加入 qB 的种子都写一行 AcquisitionOutcome `queued`，所以每日 dedup 执行器按与 C 相同的门槛放行删除：替代种子已**下载完成**，或者库存中已有更好的非空副本、且已在远端确认。单凭 `in_library` 永远不算数。
- **H — 库存 dedup 保留副本**（`rclone/manager/service.py`）：库存来源的记录，只有当最新的 RcloneInventory 扫描中还有同番号的其他非空文件夹、且该文件夹本身不在待删列表里时，才执行删除；删除前还要用 `rclone size` 确认该保留副本在远端仍非空，因为扫描结果可能已过时。否则挂起。

## 副作用

- 影片提交后的 `TorrentHistory` 行数可能比以前少。这是预期行为：history 现在只记录真正选中的分类。
- 删除 phantom 行后，对应分类会重新变为"缺失"。仍带今日/昨日徽章的影片，可能补选到此前被错误拒绝的破解无字或无字版本。

## 后续

- [x] A：不再暂存空磁链分类
- [x] A：修复 D1（删除 phantom 行）
- [x] B：SubscriptionMonitor 先上传 qB，再提交 history
- [x] C：替代种子下载完成后（或已有在远端确认的更好副本），dedup 才删除旧片
- [x] D：PikPak 任务完成前，PikPak bridge 保留 qB 副本
- [x] E：回滚的时间窗口兜底按 RunId 过滤
- [x] F：commit_session 预读状态失败时按失败处理
- [x] G：alignment 删除改经 dedup 门槛登记，且只针对 qB 已收下替代种子的番号
- [x] H：库存 dedup 保留的副本必须有内容
- [x] B–H 评审遗留：只存在于 PikPak 的副本不再被 dedup 门槛视为已完成（bridge 不再标记 AcquisitionOutcome）。
- [x] 为 PikPak 转存新增 `offloaded` AcquisitionOutcome 状态。它是终态：不会被推进到 stalled/failed，不满足 `has_completed_since`，仍可升级为 `in_library`，但不会因此放行删除。迁移 `javdb/migrations/d1/2026_11_22_acquisition_outcome_offloaded_state.sql` **尚未应用**。在应用之前，`mark_offloaded` 在 D1 上会触发 CHECK 失败并记警告（非严格 dual 模式下写入不会报错但不会生效，由写后回读发现），随后改为撤销该行的完成凭据（清除 `completed_at`；`completed` 行变为 `failed`），使已删除 qB 副本的旧完成记录无法放行清理；其他行仍按旧逻辑走 stalled→failed。只有撤销失败才算 bridge 的系统性失败（exit 1）。
- [x] 兜底 `offloaded` 标记与撤销都失败的 finalize（qB 副本删除后 D1 不可达，之后的 bridge 运行也无法重试）：`has_completed_since` 同时忽略最新 `PikpakHistory` 行为 `submitted` 或 `success` 的 hash（`submitted` 行在任何 qB 暂停/删除之前写入）。之后出现的 `failed` 行表示种子已在 qB 中恢复，因此重新计入；但若该 hash 曾有 `success` 行则不计入：那份 qB 副本已被删除，行上残留的完成记录可能早于 offload。该查询使用 `idx_pikpak_history_hash` 索引（`PikpakHistory(TorrentHash, Id)`）。已知限制：offload 之后在 qB 中重新入队的同一 hash 会一直被拦下，只能等 rclone 落库检查放行；非严格 dual 模式下 `submitted` 行写入 D1 失败只记为 drift，而 dual 读取走 D1，因此该兜底不覆盖这种情况：若此时 `offloaded` 标记与撤销也都失败，dedup 门槛可能放行并删除旧的 GDrive 副本，而替代副本只存在于 PikPak。该路径只出现在用于迁移验证的 dual 模式；生产环境使用 `STORAGE_BACKEND=d1`，不应在 dual 模式下执行真实删除。重新入队会重置凭据（`state` 回到 `queued`，新的 `queued_at` 晚于旧的 `completed_at`）。`record_queued` 写入失败时，该行会转交到 `<REPORTS_DIR>/D1/queued_retry/<session_id>.json`。rclone dedup 执行器在提交之前运行，会先重试这些文件；只要还有文件未写入，就不凭采集完成记录放行任何清理。session 提交在 drain 之前也会重试，重试仍失败则拒绝提交。该行既写不进去也无法转交（或没有可转交的 session）时，上传器以 `1` 退出；库存对齐工具在入队时 session 已提交，因此会立即重试转交文件，失败则以 `1` 退出。转交文件保存在 runner 上，运行失败时会随之丢失；这由对账兜底：若 `completed` / `in_library` 行对应的种子在其 `queued_at` 之后至少 12 小时又被 qB 重新添加，`queued_at` 会更新为 qB 的 `added_on`，只有重新添加的那份副本自身的完成才算数。在该对账运行之前，之后某次运行的 dedup 执行器仍可能看到过期的完成记录。执行器的暂扣也只覆盖其自身工作区中的转交文件：其他 runner 上的执行器（WeeklyDedup、RcloneManager、另一个采集工作流）在某次运行提交之前看不到该运行未写入的文件。这两个窗口只影响检测时间不晚于该 hash 旧 `queued_at` 的、仍待处理的 dedup 记录。这些文件的写入方和重试方都持有目录上的同一把跨进程锁，因此同一工作区中的执行器与提交不会交错执行：第二个重试方会等待第一个完成，重试期间转交的行会写入新文件，持锁进程退出时锁会自动释放。重试不会把已存储的 `queued_at` 改回更早的值。
- [x] 已将 `offloaded` 迁移和 `2026_11_22_add_pikpak_history_hash_index.sql` 应用到 D1（2026-11-23）。迁移执行器拒绝 `DROP TABLE`，所以 `AcquisitionOutcome` 的重建是用 wrangler 应用的，Web 界面可能把该迁移显示为未记录。
- [ ] 在保存本地 SQLite 镜像的主机上执行 `python3 -m apps.cli.db.sync_d1_to_sqlite --apply --force-overwrite-all`。
- [ ] 在 `javdb-autospider-web`（#59）中以关联 PR 合入 TS 后端改动（状态列表、汇总 SQL、golden fixture、生成类型），满足 ADR-017 同步规则。该 PR 已获批准，只有 e2e 任务失败，原因是 ubuntu26.04 runner 镜像上无法运行 Playwright（`main` 同样失败）。
- [x] B–H 评审遗留：7 天超期的 PikPak 任务曾在下次运行被重新提交，种子在暂停和恢复之间反复。已修复：bridge 跳过最新 `PikpakHistory` 行为已确认 pending/running phase 的 7 天超期的 hash（`phase=unknown` 或 phase 为空的超期仍会再提交一次）。
- 已知限制，接受（不修复）：运行前就已在 qB 中的 alignment 升级种子保留较早的 `queued_at`，它对应的删除要等中字副本出现在库存中才放行，而不是靠完成信号。这只是延迟：闸门的 `queued_at >= detected_at` 过滤只会排除旧行，不会放行它；而且每个 alignment 删除对都是同一族中用中字替换无字的文件夹。无字文件夹会保留到中字副本落到 GDrive 为止。
- [x] 决定写入或删除的 AcquisitionOutcome 读取改为通过 `execute_authoritative` 直接读 D1：在 `DualConnection` 下，D1 读取失败时直接抛错，不再由滞后的 SQLite 镜像代答。覆盖范围：`revoke_completion` 的循环读取与最终落地检查、`mark_offloaded` 的写后回读、`has_completed_since`（dedup 删除门槛）、对账的列表读取（`list_active`、`list_credentialed`、`list_failed`、`list_pending_landing`）以及 `_wrote` 的回读。展示类与尽力而为的读取保持普通路径。仅影响 dual 模式；`STORAGE_BACKEND=d1` 下读取失败本来就会抛错。dual 模式下 D1 读取失败现在按失败处理：dedup 门槛暂扣该行，`mark_offloaded` 返回 False 且 PikPak bridge 以 `1` 退出，对账 `run()` 抛错，`run_ownership` 中止所有来源（其 `list_pending_landing` 调用不在任何 try 内）；对账 CLI 会报告该错误。
- [x] 对账中决定写入的 OwnershipLedgerRepo 读取改为直接读 D1：`list_by_source`（增量写入）、`list_present_video_codes`（决定 `mark_in_library_batch`）以及 `mark_absent` 的清扫读取，在 `DualConnection` 下 D1 读取失败时抛出异常，不再由 SQLite 镜像代答。dedup 一侧的读取保持普通读取：删除仍须通过读 D1 的 `has_completed_since`。
- [x] 回滚：给定 `--run-id` 时，隐式 `--run-started-at` 回退会排除 `RunId` 为空的 session。`--include-orphaned` 以及不带 `--run-id` 的纯 `--run-started-at` 保持不过滤。
- [x] P1 静默失败项（run 显示绿色但实际什么都没做）：
  - [x] 索引校验器的"内容结束"启发式判断：Rust 和 Python 中都已移除 >20KB 规则。新增的每日索引守卫在 session 和详情阶段之前运行，以下四种情况会 exit 1：有未读页、因内容结束而停止、第 1 页没有今日/昨日卡片、新卡片中至少 3 张（且至少四分之一）没有已知磁链标签。第 1 页新卡片不足一半时只警告。ad-hoc 和 `--href-file` 运行不受此守卫约束。
  - [x] 索引页/详情页失败现在影响退出码：完整回退后仍有未读索引页时 exit 1；尝试了至少 10 个详情页且都没有产出磁链时，运行失败。
  - [x] 并行模式下的 ad-hoc 登录：放弃登录的任务会让运行失败（`AdhocLoginFailedError`）。租约释放后，或经过一个租约 TTL 仍无进展时，被挂起的登录任务会被放出。登录冷却期内如果没有其他 runner 持有租约，任务会立即失败，除非已有其他 runner 发布了 cookie。
  - [x] PikPak 退出码：只在系统性故障时 exit 1，包括登录/token 失败、任务列表不可读、批量处理出现意外错误或崩溃、PikpakHistory 写入失败。该步骤设为 `continue-on-error`，邮件显示 FAILED。在任何 qB 暂停或删除之前先写入 `submitted` 记录。回滚会保留 `PikpakHistory`。
  - [x] 设置了 `continue-on-error` 的 dedup/file filter 步骤：失败时邮件标为 `⚠ DEGRADED`，运行本身保持绿色。
  - [x] qB 种子列表读取失败时 file filter 现在 exit 1。
  - [x] 内容过滤掩盖解析器回归：过滤所需数据缺失时，该影片按放行处理。如果至少 10 个已解析页面全部缺少过滤数据，运行失败。
- [x] P2 项：
  - [x] yesterday 跳过判断的截止日期：昨日影片只有在今天访问过时才跳过（Python 和 Rust 均已修改）。代价是每天约多抓 140 个详情页。
  - [x] `has_complete_subtitles` 改为根据 TorrentHistory 类型判断完整性。D1 只读统计显示 PerfectMatch/HiRes 过期漂移为 0（共 45,219 部影片），无需修复数据。
  - [x] file filter：想要的文件全部过小时，不动该种子，只记 WARNING。完成种子的清理会记入 AcquisitionOutcome。
  - [x] 被拒种子取消暂存失败时，会在 session 提交时重试（`unstage_retry/<session_id>.json`）；重试仍失败则拒绝提交。
  - [x] AcquisitionOutcome `queued` 写入失败时按同样方式重试（`queued_retry/<session_id>.json`），dedup 执行器会先重试，转交未完成时不信任任何完成记录。运行失败导致转交文件丢失时，由对账把种子被 qB 重新添加过的已完成行重新入队。
  - [x] qB 默认分类按 action 统一：daily 用 `Daily Ingestion`，ad hoc 用 `Ad Hoc`。
  - [x] Reconcile 扫描所有 qB 分类，包括顶级。新增一次性 `--repair-failed-live`，把哈希仍在 qB 中的 `failed` 行重置为 `stalled`；不带 `--apply` 时只是 dry run。
  - [x] Rust 分类器现在会输出 resolution 和 file count。新增一次性工具 `apps.cli.ops.backfill_torrent_quality`，为写入值为 NULL/0 的行重新抓取详情页，默认 dry run。
  - [x] rclone：`--root-path` 必须与 `RCLONE_FOLDER_PATH` 一致。删除执行器会先确认远程上存在配置的根目录，此后 `directory not found` 视为已删除。
  - [x] 当 `STORAGE_BACKEND=d1` 时，DailyIngestion 的并发组按触发源拆分（sqlite / dual 保持一个组：它们会提交完整的 `reports/*.db` 快照）。手动运行写入自己的 `Javdb_Manual_<time>.csv`。
  - [x] 删除了失效的软告警 `worker_stage_rollback_failed` 和 `d1_request_count_audit_baseline_ratio`，并清理了过时的 audit 模式引用。
- [x] rclone inventory 扫描 session 现在带上 `GITHUB_RUN_ID` / `GITHUB_RUN_ATTEMPT`（`rclone/manager/service.py` 中 CLI 与 API 两个创建点），因此卡住的 session 会在 48 小时后被 `StaleSessionCleanup` 回滚，并删除其 `RcloneInventoryStaging_<sid>` 表。没有这些环境变量的本地和 Docker API 扫描仍不带 RunId，需要用 `--session-id` 手动回滚。副作用：swap 已成功但 `mark_session_committed` 失败的扫描也会被 cron 回滚，其 ReportSessions 行会被删除；线上 `RcloneInventory` 不受影响，因此 `rclone_inventory` session 被 `stale_timeout` 清理并不代表扫描失败。
- [x] 运维操作：
  - `ReconcileLibrary` `repair_failed_live=dry-run`：需要重置的行为 0，因此无需 apply。
  - `backfill_torrent_quality`：正通过 `BackfillTorrentQuality.yml` 分批执行（先 dry run，再 `--apply`）。
  - `vars.RCLONE_FOLDER_PATH` 已设为媒体库目录（`gdrive:/剧集/不可以色色/JAV-Sync`）。
  - 加盖 RunId 之前遗留、卡在 `in_progress` 的 rclone inventory 扫描 session：D1 中没有（26 个已提交，1 个失败），也没有 `RcloneInventoryStaging_*` 表，无需回滚。
- [x] 仅记录项（现已修复）：
  - [x] rollback 中失效的 drift/orphan_pruned exit-4 路径：已删除。exit 4 现在只表示某个 session 的回滚抛出异常，或同一次运行中出现不同类型的拒绝；已有单元测试固定该路径。
  - [x] commit_session 遇到缺失的 ReportSessions 行：CLI（IllegalTransition，exit 1）和库入口（LookupError）本来就按失败处理。真正静默的是共用的排空与恢复原语（`db_commit_session_history` / `db_resume_finalizing_session`），它们返回全零计数。现在两者都抛出 `LookupError`，因此 inventory alignment、stale session 恢复和 rollback 自动恢复会失败，而不再把空排空报告为已提交。行缺失主要是因为 rollback 删除了 `ReportSessions`。
- 已调查，不是 bug：自 2026-09-10 起 PikpakHistory 没有新增行，是因为没有种子在下载中状态超过 3 天的阈值。2026-11-21 新增的约 2,000 个种子会在 2026-11-24 达到阈值，届时 bridge 会有一次长时间运行。
