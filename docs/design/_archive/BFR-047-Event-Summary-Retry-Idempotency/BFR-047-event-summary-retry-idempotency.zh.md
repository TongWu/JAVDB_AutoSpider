# BFR-047：事件摘要重试导致重复计数

**状态：** Fixed
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B11
**影响位置：** `javdb/pipeline/events/consumer.py`、`javdb/storage/repos/pipeline_event_repo.py`
**跟踪 Issue：** [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293)
**英文版本：** [English](BFR-047-event-summary-retry-idempotency.md)

## 症状

摘要已递增、游标尚未推进时发生中断，会在重试时再次累计同一事件。影响仅限附加型 `RunEventSummary` 投影；权威的 MovieHistory 与 pending-history 提交路径不受影响。

## 根因

`RunEventSummaryConsumer` 对每个事件执行 `count = count + excluded.count`，随后在独立请求中推进游标。D1 的 `commit()` 不能将已经完成的 HTTP 请求合并为一个事务，因此游标失败会留下已持久化但非幂等的递增。

PR #310 的评审发现了 `STORAGE_BACKEND=dual` 下导致计数错误的第二条路径：

- `DualConnection` 会把失败的 D1 写入记录为漂移并正常返回，SQLite 则保留该语句。`STRICT_DUAL_WRITE` 只在 `commit()` 时拒绝提交，而此时后续请求已经到达 D1。
- 消费者从未检查这一结果。当某页贡献中的一个 D1 请求 chunk（`D1_BATCH_LIMIT`，默认 50 条语句）失败时，重建和游标推进仍会到达 D1。下一次运行从该页之后开始，缺失的贡献不会再被重试，权威 D1 摘要因此永久少计。
- 同一分析还发现，D1 游标行创建失败会产生相同后果：generation 栅栏随后会拒绝所有 D1 贡献，而之后的游标 upsert 会在该页之后创建这一行。

## 修复

每条摘要贡献现在在 `RunEventSummaryAppliedEvent` 中拥有持久化身份：`(consumer, generation, event_seq)`。消费者以 `INSERT OR IGNORE` 写入贡献，再从账本重建本页所涉 session 的 `RunEventSummary` 行；由于 D1 限制单条语句最多绑定 100 个参数，每个原子 D1 `batch_execute` 请求最多处理 90 个 session。每个 D1 batch 是原子的，但设计刻意使每个跨请求边界都可安全重放，而不是宣称整页 HTTP 请求具备事务性。

游标仅在其 generation 仍与消费者读取的 generation 相同时单调推进。`--replay` 以原子方式递增 generation、清空账本和投影并重置游标；在重置前读取事件的消费者既不能写入当前 generation 的贡献，也不能推进新的游标。

D1 migration 还会从 `PipelineEvent` 回填到已保留的 `run_event_summary` 游标为止的当前 generation 账本。部署必须在更新后的消费者运行前完成该 migration；随后首个普通增量页无需 `--replay` 即可保留历史计数。升级前被原缺陷多计的计数会在其 session 下次重建时得到纠正；`--replay` 可一次纠正所有 session。在 migration 与部署之间不得运行升级前的消费者：它推进游标却不写账本行，下一次重建这些 session 时会丢失其贡献。若它已运行，请在部署后执行一次 `--replay`。

六项由评审驱动的后续修复完善了本次修复：

- migration 现在带有标准的 `wrangler d1 execute javdb-reports` 头部。`POST /api/migrations/{migration_id}/run` 只从这一行解析目标数据库，因此此前会以 `migrations.target_db_unresolved` 拒绝该文件。
- `RunEventSummaryRepo` 与 `PipelineEventRepo.ensure_cursor_state()` 会在每个摘要批次及游标行创建前后比较 `DualConnection.d1_failure_count`，与 reports 状态迁移和 rclone inventory 路径已有的做法一致。新增的 D1 失败会在任何重建或游标推进之前抛出异常；`get_db()` 回滚 SQLite，重试时已写入 D1 的贡献会被去重。纯 SQLite 与纯 D1 连接不受影响。
- 此前每一页都会重建整个摘要：它会重写所有 session 的行并扫描整个账本，成本随历史而非页大小增长；当 `D1_BATCH_LIMIT` 为 1 时，其 `DELETE` 与 `INSERT` 还可能分别进入不同的 D1 请求。现在每页只在原子请求中重建本页的 session，并由 `(consumer, generation, session_id, event_type)` 索引 `idx_run_event_summary_applied_session` 支撑该聚合。
- `D1AccessPort` 会重发响应丢失的批次，而 `--replay` 原先执行 `generation = generation + 1`。重发的 replay 因此使 D1 前进两个 generation，而 dual 模式的 SQLite 镜像只前进一个，此后镜像的所有贡献和游标更新都被栅栏拒绝，且不会记录任何漂移。现在 replay 只把游标向上移到固定目标（读取到的 generation 加一），并将两个删除都限定在该目标上，因此重复执行不会改变任何内容，并保留消费者已向目标 generation 写入的贡献。
- replay 重置与重建原本共用一个 `get_db()` 事务。D1 在请求成功后即保留其结果，因此在 dual 模式下后续某页失败时，`get_db()` 会把 SQLite 镜像回滚到落后于 D1 的 generation。栅栏随后拒绝镜像此后的所有贡献和游标更新，而精确的比较并交换也使镜像在下次 replay 时依旧落后。现在 `apps.cli.ops.events` 会在重建前单独提交重置。由于游标只会向上移到目标值，已经落后的镜像会在下一次 `--replay` 时重新对齐。
- `DualConnection.execute()` 会用 SQLite 镜像应答失败的 D1 读取。落后的镜像 generation 随后会让 replay 算出 D1 已持有的目标值，使 D1 保留原投影而镜像被清空；或让消费者的某页写入被栅栏拒绝的贡献，而 D1 上没有任何推进。现在消费者对游标、generation 和事件页的读取都通过 `DualConnection.execute_authoritative()`，D1 读取失败即抛出异常。D1 与镜像还各自为事件编号，因此镜像页可能把 D1 贡献关联到其他事件。

## 副作用

摘要仍然是可重建的附加型投影，且依旧不参与权威 session 成功判定。并发的 `run_event_summary` 消费者共享同一逻辑所有者（consumer 名称加 generation）：唯一账本会忽略重复事件工作，过期进度不能使游标倒退。其他消费者投影保留原有 replay 路径；generation 栅栏仅限本摘要修复范围。由于单文件 SQLite 数据库会移除列 DEFAULT，它们写游标时仍显式写入 `generation`（新行恒为 0），因此 `apps.cli.ops.events` 的所有消费者都需先应用该迁移。

在 dual 模式下，D1 写入失败现在会使消费者运行失败，而不是提交仅存在于 SQLite 的进度。D1 摘要保持在上一个完整状态，直到重试成功。`--replay` 会在重建前提交重置，因此重建失败后两个数据库都保留该重置；重新执行 `--replay` 会从 `seq` 0 重建两者。

## 验证

- 游标中断后的重试测试证明原始失败边界后每个事件仍只有一条贡献。
- SQLite 支撑的 D1 batch double 会持久化多事件页中非空的首个 chunk、在下一 chunk 中断，并证明重试后每个事件恰好贡献一次。
- 并发过期消费者和 replay 栅栏测试证明游标单调、不重复贡献，并可在重置后安全重建。
- 基于真实 `D1Connection`（仅替换 HTTP，每个请求为一个事务）的真实 `DualConnection` 在 strict 与非 strict 模式下分别使第二个贡献 chunk 或游标行创建失败。加入防护前，D1 游标会推进到页末，而 D1 摘要缺少 `SessionFailed`。现在本次运行会中止，D1 游标保持不变，重试后 D1 与镜像中每个事件恰好只有一条贡献。
- 响应丢失后重发的 replay 批次使 D1 与 dual 模式镜像保持相同的 generation 和贡献；延迟的重复执行保留目标 generation 的进度；全新数据库只进入一次 generation 1。
- 通过真实 `get_db()`，首页在 D1 上失败的 replay 会让 D1 与镜像保持相同 generation，随后的普通重试使两者拥有相同的游标、贡献和摘要。已落后 D1 一个 generation 的镜像会在下一次 replay 时重新对齐。
- replay generation、消费者游标或事件页的 D1 读取失败时会抛出异常，D1 与落后的镜像均保持不变，而不是由镜像应答。
- 第二页只重写其 session 的摘要行；涉及 181 个 session 的页会在 D1 参数上限内分三个原子请求重建；在 `D1_BATCH_LIMIT=1` 下失败的重建会保留原摘要直至重试。两条升级路径都会创建账本索引。
- migrations 端点会把真实文件应用到 `reports`，包括其受游标约束的回填；每个已发布的 D1 migration 都必须恰好声明一个目标数据库。
- 存储语义配置中的 B11 探针基于 migration 派生的结构运行，且不再带 xfail 标记。

## 后续工作

- [x] 在 [PR #310](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/310) 中完成 [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293) 所跟踪的限定修复并完成验证。
- [x] 在 [PR #310](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/310) 中完成双语 BFR 的根因、受支持的 D1 机制、并发保证和回归证据记录。
- [x] 声明 migration 的 `javdb-reports` 目标，使 migrations 端点能够应用它（PR #310 评审 `discussion_r4064028860`）。
- [x] 当 dual 模式吞掉 D1 写入失败时，在重建或推进游标之前中止消费者（PR #310 评审 `discussion_r4064079810`）。
- [x] 仅重建本页的 session，使用原子 D1 请求并以账本索引支撑（PR #310 评审 `discussion_r4091947928`、`discussion_r4091947956`）。
- [x] 记录在 migration 与部署之间不得运行升级前的消费者（PR #310 评审 `discussion_r4091947918`）。
- [x] 使 replay 重置可安全重复执行，避免重发的 D1 批次将 dual 模式镜像栅栏在外（PR #310 评审 `discussion_r4109831340`）。
- [x] 在重建前提交 replay 重置，并允许 replay 将落后的 dual 模式镜像移到 D1 的目标 generation（PR #310 评审 `discussion_r4109887160`）。
- [x] 消费者的游标、generation 与事件页从 D1 读取，不使用 SQLite 读取回退（PR #310 评审 `discussion_r4109926720`、`discussion_r4109926724`）。
