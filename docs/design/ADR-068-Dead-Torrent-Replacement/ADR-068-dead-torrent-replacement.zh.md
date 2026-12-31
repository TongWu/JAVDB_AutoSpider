# ADR-068：种子无法下载时换用其他种子

**状态 (Status):** Accepted
**日期 (Date):** 2026-12-26
**作者 (Author):** Ted
**关联实现计划 (Related Implementation Plans):** [IMP-ADR068-01](IMP-ADR068-01-dead-torrent-replacement.md)
**D1 写入类别 (D1 Write Class):** n/a（没有新表、新列或新的写入路径）

## 背景 (Context)

有些种子用现有的任何方法都下载不了。qBittorrent 3 天内没下完，PikPak bridge 就把它提交给
PikPak，而 PikPak 又以 `Task connection timeout` 失败，种子随后回到 qBittorrent。

目前没有任何环节会尝试同一影片的其他种子：

- 爬虫每个分类只选一个磁力链接，其他候选直接丢弃。
- 失败的种子仍在 `TorrentHistory` 中，爬虫因此认为该分类已经拥有。只有 LTX 版本或大小超过
  30% 的种子才会替换它。
- bridge 之后的运行会把同一个种子再次提交给 PikPak。

问题规模如下，数据来自 2026-12-25 的 `reports/pikpak_bridge_history.csv` 和 2026-12-21 的
Google Drive 扫描，按番号匹配：

| 最新 PikPak 结果为连接超时的种子 | 数量 |
| --- | --- |
| 总数 | 78 |
| 影片不在库中，且没有其他种子提交过 PikPak | 43 |
| 影片不在库中，但有其他种子提交过 PikPak | 5 |
| 影片已在库中 | 30 |

## 决策 (Decision)

重新抓取这类影片的详情页，排除失败的种子，由现有的选种规则选出下一个。新种子走定时
DailyIngestion 正常的爬虫、上传和提交步骤。

### 考虑过的方案 (Approaches Considered)

| 方案 | 未选用的原因 |
| --- | --- |
| **重新抓取详情页**，已选用 | 每部影片多一次页面请求 |
| 首次抓取时保存其他候选 | 需要新建 D1 表，对已抓取过的影片无效，也看不到之后发布的种子 |

### 设计决策 (Design Decisions)

D1. **死种。** 同时满足以下条件的种子视为死种：

- 最新的 `PikpakHistory` 行是 `Task connection timeout` 失败，且提交时间距今至少 8 天。失败行没有
  自己的时间；失败在次日被发现，因此相当于回到 qBittorrent 约 7 天。如果 PikPak 当场拒绝，就没有提交
  记录，这 8 天改从种子加入 qBittorrent 时算起。
- 在 `PikpakHistory` 中没有 `success` 行。
- 其 `AcquisitionOutcome` 不是 `completed` 或 `offloaded`，且没有完成时间。单凭 `in_library` 不算
  完成：它按番号设置，可能来自另一个种子。

`File deleted`、`Save failed` 和 PikPak 空间已满不算，因为它们不能说明种子有没有源。

D2. **不再第二次提交 PikPak。** 连接超时后，bridge 不再提交该种子。它在 qBittorrent 中继续
下载，不会被暂停。

D3. **所有爬虫运行都排除死种，** 定时和手动都一样。死种会从页面的磁力链接中排除，否则 30% 大小规则
可能用更大的死种替换掉较小的新种子。对于 D5 的影片（不论上次访问时间），死种还会从载入的历史中
排除。其他影片的死种保留在历史中，否则已在库中的影片会被重新下载。

D4. **选种规则不变。** 历史中排除死种后，该分类视为缺失，于是选取该分类的下一个候选。没有候选
时，由现有规则决定是否需要其他分类。

D5. **重新抓取哪些影片。** 影片需满足：

- 有死种；
- 没有其他种子处于 `completed`、`in_library` 或 `offloaded`，也没有其他种子曾由 PikPak 成功转存；
- 番号不在 rclone 库存中。没有库存数据时不重新抓取任何影片；
- 死种不超过 3 个，即最多替换 3 次；
- 页面上次访问距今至少 7 天。没有可用候选的影片因此每 7 天再试一次，也能发现新发布的种子。

D6. **每次定时运行最多 20 部，** 最久未访问的优先。它们加入正常运行的详情页列表，共用同一个
Session、CSV 和回滚。

D7. **替代种子到手之前，死种留在 qBittorrent 中。** 同一影片中，在死种加入 qBittorrent 之后才入队的
种子变为 `offloaded`，且没有其他种子处于 `completed` 或 `in_library`，bridge 才删除死种及其未下完的文件：
已下完的文件可能还在 qBittorrent 磁盘的同一路径上，删除死种会连它们一起删掉。`in_library` 按番号设置，可能指之前就在
库中的旧版本。如果死种先下完，则保留；加入所在 qBittorrent 实例不足 8 天的副本也保留。
删除前，bridge 会再次向 qBittorrent 查询该副本。替代种子重新入队之前的 PikPak `success` 不算数。

D8. **放弃。** 死种超过 3 个的影片只在运行日志中列出，不再重新抓取。

D9. **仅限数据库模式。** 这些规则依赖 `AcquisitionOutcome`，而 CSV-only 模式没有这张表，因此该
模式下行为不变。

## 影响 (Consequences)

### 正面 (Positive)

- 影片不再卡在一个没有源的种子上。
- 对已抓取过的影片同样有效，不需要迁移。
- PikPak 不再收到注定失败的重复提交。

### 负面 (Negative)

- 每天最多多抓 20 个详情页。按每页 21 秒，单个代理约需 7 分钟。
- 替代种子的质量可能更低：更小，或没有字幕。
- 连接超时也可能是 PikPak 的临时故障。代价是多下载一次，因为在 D7 生效前旧种子一直留在
  qBittorrent 中。
- 两个种子都下完时，两份都会保留。
- 只要该影片有任一种子由 qBittorrent 自己下完，bridge 就不会删除死种，需要手动清理。

## 参考 (References)

- [ADR-067](../ADR-067-Crawl-Pacing/ADR-067-crawl-pacing.zh.md)：每页耗时
- [BFR-052](../BFR-052-Production-Chain-Data-Loss-Audit/BFR-052-production-chain-data-loss-audit.zh.md)：PikPak bridge 状态与清理规则

## 状态记录 (Status Log)

- 2026-12-26：Proposed。
- 2026-12-26：Accepted。阅读代码时明确了 D1、D3、D5 和 D7：失败行没有时间，`in_library` 按番号设置，
  而且从历史中排除已在库中的影片的死种会导致重新下载。
- 2026-12-28：公开发布的代码审查后修订 D1 和 D7。被 PikPak 当场拒绝的种子没有提交时间，此前既不重试也不
  替换；死种可能在替代种子的文件仍在同一磁盘上时被删除。
- 2026-12-30：公开发布的第二轮代码审查后修订 D7：只有 `offloaded` 才允许删除，`in_library` 不再算数。
  D5 补充写明代码原本就计入的 PikPak 成功转存。
- 2026-12-31：再次修订 D7：即使已有种子 `offloaded`，只要该影片还有 `completed` 或 `in_library` 的种子，
  也不删除死种。
