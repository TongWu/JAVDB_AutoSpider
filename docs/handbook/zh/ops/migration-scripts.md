# 迁移脚本

用于升级数据库架构、清理历史数据和在格式之间转换的工具。

## 主要迁移入口

```bash
python3 -m javdb.migrations.migrate_to_current --help
```

`migrate_to_current.py` 是 SQLite 架构升级的主要入口。支持可选的日期时间标准化和演员信息回填。使用 `--help` 查看所有可用选项。

## 一次性和旧版辅助脚本

`javdb/migrations/tools/` 目录包含用于特定升级任务的一次性迁移脚本。

### cleanup_history_priorities.py

从历史文件中删除重复条目。

- 确保数据完整性
- 可安全多次运行（幂等）

```bash
python3 javdb/migrations/tools/cleanup_history_priorities.py
```

### update_history_format.py

将旧历史格式迁移到新格式。

- 将 `parsed_date` 转换为 `create_date` / `update_date`
- 自动向后兼容

```bash
python3 javdb/migrations/tools/update_history_format.py
```

### rename_columns_add_last_visited.py

重命名日期列并添加 `last_visited_datetime` 字段。

- 升级以支持新历史格式时必需

```bash
python3 javdb/migrations/tools/rename_columns_add_last_visited.py
```

### migrate_reports_to_dated_dirs.py

将平铺的报告文件迁移到 `YYYY/MM/` 日期子目录结构中。

- 升级到新的报告目录结构时必需
- 支持 `--dry-run` 以在不移动文件的情况下预览变更

```bash
# 先预览变更
python3 javdb/migrations/tools/migrate_reports_to_dated_dirs.py --dry-run

# 应用变更
python3 javdb/migrations/tools/migrate_reports_to_dated_dirs.py
```

### reclassify_c_hacked_torrents.py

重新分类具有特定命名模式的种子。

- 更新种子类型分类
- 在分类规则变更后使用

```bash
python3 javdb/migrations/tools/reclassify_c_hacked_torrents.py
```

### backfill_torrent_quality（BFR-052）

BFR-052 之前，Rust 磁链分类器不返回分辨率和文件数。因此凡是装了 Rust wheel 的运行（所有 GitHub Actions 运行）写入的 TorrentHistory 行，`ResolutionType` 都是 NULL、`FileCount` 都是 0，`MovieHistory.HiResIndicator` 也从未被设置。`apps.cli.ops.backfill_torrent_quality` 通过重新抓取每部影片的详情页来修复这些行。

- **读取范围：** 至少有一条 TorrentHistory 行 `ResolutionType IS NULL` 或 `FileCount = 0` 的影片，按 `MovieHistory.Id` 顺序、从 `--after-id` 之后开始。`--since` 只处理最后一次写入在该日期当天或之后的行（取 `DateTimeUpdated`，没有时取 `DateTimeCreated`；例如 Rust wheel 上线的那天），因此也会覆盖被 Rust 时期运行改写过的旧行。不传时扫描所有这类行。
- **抓取方式：** 走爬虫自己的详情页后端。爬虫开启代理（`PROXY_MODULES`、`--use-proxy` / `--no-proxy`）且 `PROXY_MODE = 'pool'`、代理多于一个时，在代理池上并行抓取；否则顺序抓取。
- **写入内容：** 按 info-hash 把每行的磁链与页面上的磁链对应起来。只填补缺失的 `ResolutionType` / `FileCount`；其间被其他写入方填上的值会保留。带 `--apply` 时，每部抓取成功的影片都会重新计算 `MovieHistory.HiResIndicator`，即使没有任何行被修改。该标记先于各行写入，因此某行写入失败时，该影片仍是候选，下一次运行会把两者一起修好。各行写完后，再按实际存储的值重新计算一次该标记，因此不会因为并发写入方保留了自己的值而误标 4K。没有 info-hash 的磁链永远不会被匹配。不改动任何其他列（包括 `DateTimeUpdated`）。写入经由 `get_db`，所以在 `STORAGE_BACKEND=d1` 下写到 D1。
- **默认 dry run：** 不带 `--apply` 时只抓取并记录将要做的修改，不写任何数据。
- **可续跑：** 每次运行最多处理 `--limit` 部影片，每批 `--batch-size` 部，结束时打印 `count=` 和 `next_after_id=`（同时追加到 `$GITHUB_OUTPUT`）。把 `next_after_id` 作为下一次的 `--after-id`；`count=0` 表示扫描完成。

操作步骤：

1. 在 D1 上查看规模（只读）：`SELECT COUNT(DISTINCT MovieHistoryId) FROM TorrentHistory WHERE ResolutionType IS NULL OR COALESCE(FileCount, 0) = 0;`
2. 先预览一小批：`python3 -m apps.cli.ops.backfill_torrent_quality --after-id 0 --limit 20`。
3. 分批 apply，把 `next_after_id` 作为 `--after-id`、`requests_per_proxy` 作为 `--requests-so-far` 传回，直到 `count=0`。出现 `stop_reason=` 表示工具按[批量任务规则](../self-hoster/configuration.md#批量任务)提前停止，即使 `count=0` 也是如此。
4. 抓取失败的影片会被游标跳过。汇总会打印 `fetch_failed=`，有失败时还会打印 `fetch_failed_ids=`，列出它们的 MovieHistory Id。用 `--movie-ids <ids> --apply` 精确重跑这些 Id（逗号分隔，使用相同的 `--since`；不能与 `--after-id` 同用）。不要用 `--after-id <id - 1> --limit 1`：目标影片已不是候选时，它会选中下一部影片。不要从 `--after-id 0` 重新开始：本来就会保持 NULL / 0 的行（磁链名称和标签都没写分辨率，或页面报告 0 个文件）仍然匹配，那样几乎会把所有影片再抓取一遍。
5. 写入失败不会被悄悄跳过：汇总会打印 `write_failed_ids=`，工具以退出码 1 结束。游标仍会越过这些影片，因此排除故障原因后：
   - 用 `--movie-ids <ids> --apply` 重跑写入失败的 Id，并使用相同的 `--since`。这会填补写入失败时留空的行，并重新计算该标记。如果某部影片的所有行都已填好（例如失败发生在最后一次 `HiResIndicator` 重新计算、且并发写入方保留了非 4K 的值），主模式不会再选中它，直接跳过。
   - 然后无论上一步打印什么，都用相同的 `--since` 运行 `--recompute-hires --movie-ids <ids> --apply`。不要根据 `count=` 判断：
     - `--recompute-hires` 不抓取任何页面。它遍历拥有在 `--since` 当天或之后写入的 TorrentHistory 行的影片（同样按 `DateTimeUpdated`，没有时取 `DateTimeCreated` 过滤，选择方式同样是 `--movie-ids` 或 `--after-id` / `--limit` / `--batch-size`），凡是 `HiResIndicator` 与已存储的行不一致（`ResolutionType >= 2560`）的，就按已存储的行重写该标记。
     - 不带 `--apply` 时为 dry run；会打印 `flags_fixed=`。它是幂等的，可放心重试，在 SQLite 和 D1 上行为相同。

第 4、5 步的重跑使用同一组代理抓取。24 小时内，也要把请求数传给它们，恢复第 3 步时则使用它们打印的新请求数。`--recompute-hires` 不抓取页面，不需要传。如果 Id 数量超过 `--batch-size`，重跑也可能提前停止：再次运行时，只传清单中大于它所打印的 `next_after_id` 的 Id，以及它报告失败的 Id。

`BackfillTorrentQuality.yml`（手动触发，self-hosted runner，`STORAGE_BACKEND=d1`）可代为执行第 2-3 步：它最多运行 `max_batches` 批、每批 `limit` 部影片，把每批的 `next_after_id` 作为下一批的起点，遇到 `count=0`、第一次非零退出（写入失败）或触发[批量任务规则](../self-hoster/configuration.md#批量任务)时停止。最后一种情况下，摘要会显示 "Stopped early"，表示扫描尚未完成。任务摘要会列出每一批，以及续跑用的 `after_id` 和 `requests_so_far`。如果上一次运行结束已超过 24 小时，`requests_so_far` 保持 `0`。除非 `dry_run=false` 且 `confirm_production=I-UNDERSTAND`，否则只做 dry run。第 4-5 步（`--movie-ids`、`--recompute-hires`）仍需手动执行。

当磁链已不在详情页上时，该行保持未解析（`rows_unresolved=`）；当磁链名称和标签都没有标明分辨率时，`ResolutionType` 保持 NULL。

```bash
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.backfill_torrent_quality --after-id 0 --limit 20
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.backfill_torrent_quality --after-id 0 --limit 500 --apply
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.backfill_torrent_quality --recompute-hires --since 2026-09-01 --after-id 0 --limit 5000 --apply
```

## 何时运行迁移脚本

在以下情况下运行迁移脚本：

- 从项目的旧版本升级
- 历史文件显示重复条目
- 新版本中引入了格式变更
- 在 bug 修复或分类变更后需要清理数据

## 重要说明

- **务必先备份**：在运行任何迁移脚本之前，备份 `reports/parsed_movies_history.csv` 和 SQLite 数据库（`reports/history.db`、`reports/reports.db`、`reports/operations.db`）。
- **从仓库根目录运行**：所有脚本都需要从项目根目录运行。
- **优先使用 `--dry-run`**：支持 `--dry-run` 的脚本应在应用变更前先预览。
- **尽可能幂等**：大多数清理脚本可安全多次运行，但始终建议先通过 dry run 验证。

## WeeklyDedup 后续对齐

`WeeklyDedup.yml` 会在去重任务成功后调用可复用的 `Migration.yml` 库存历史对齐。手动 WeeklyDedup 预览会让子流程继续使用 `dry_run=true`，并禁用子流程默认的 qBittorrent 升级入队，因此不会发生数据库/历史记录变更或 qB 入队，但仍可能写入预览制品（包括结果 CSV/JSON 文件）。手动真实运行必须设置 `dry_run=false` 且提供 `confirm_production=I-UNDERSTAND`；该确认会传递给子流程。计划的每周运行仍是有意的真实运行；由于计划任务没有操作员输入，它使用由工作流自身提供的确认。
