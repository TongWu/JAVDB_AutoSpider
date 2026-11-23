# D1 工作流回滚（Pending 模式）

如需在隔离的一次性 D1 目标中验证备份可恢复性，请参见 [D1 备份恢复演练](d1-rehearsal.md)。

本文档是操作员在 pipeline 运行中途失败后，回滚 Cloudflare D1（及 SQLite）部分写入的参考手册。涵盖内容：

- **pending** 写入路径；这是当前唯一支持的 history 写入模式。
- 迁移后各表的状态。
- `DailyIngestion.yml` / `AdHocIngestion.yml` 中的自动 `cleanup-on-failure` 任务。
- 手动 `RollbackD1.yml` 工作流。
- "重新运行失败任务"安全矩阵——告诉你何时可以安全地点击 GitHub 原生的重试按钮而无需先执行 rollback。
- 直接 CLI 使用方式及已退役 audit 模式的历史上下文。
- Phase 3 告警 + ADR-006 **告警-暂停**（`pending_session_verify`、健康快照、`pipeline_paused_until`）。原 audit 自动回退已由 ADR-006 PR-D 于 2026-05-16 退役；严重告警现在暂停 pipeline 而非降级到 audit 模式。
- 6 步预升级验证手册。
- **附录 A** — 遗留 audit 历史上下文。Audit Mode、audit 表与 AuditArchive 工具已由 ADR-005 退役。

> ADR-005 退役（2026-05-22）：`WriteMode='audit'` 写入路径、`MovieHistoryAudit` / `TorrentHistoryAudit` 表、audit replay 分支和 AuditArchive 工具均已移除。遗留 `audit` 请求会降级为 `pending`。

> 摄取完美回滚 — `MovieHistory` / `TorrentHistory` 现在**仅在**提交时才被修改。Spider / detail / qb_uploader / pikpak_bridge 将每次写入暂存到 `PendingMovieHistoryWrites` / `PendingTorrentHistoryWrites`；成功的运行在一次遍历中将这些行导入正式表；失败则删除暂存行，而非重放。

> 每个执行 D1 写入的工作流运行现在都逻辑上绑定到单个 `ReportSessions.Id` — 即 **session_id** — *以及*从 `GITHUB_RUN_ID` / `GITHUB_RUN_ATTEMPT` 派生的 `(RunId, RunAttempt)` 对。Rollback 可以通过任一方式寻址；运行标识是首选查找路径，因为即使 spider 没有输出 session id，它也能找到该运行的每个 session。它读取 `ReportSessions`，所以行已被删除的 session 不会再被找到。

## 目录

- [摘要](#摘要)
- [D1 Recovery Outbox](#d1-recovery-outbox)
- [瞬时 D1 故障处理（熔断器）](#瞬时-d1-故障处理熔断器)
- [策略概要（仅 Pending）](#策略概要仅-pending)
  - [为什么 history 需要 audit 表？*（仅历史背景）*](#为什么-history-需要-audit-表仅历史背景)
  - [SessionId 生成（2026-05-08+）](#sessionid-生成2026-05-08)
  - [Rollback CLI 查找优先级](#rollback-cli-查找优先级)
  - [提交时的 Pending 清理](#提交时的-pending-清理)
  - [冒烟测试清理策略](#冒烟测试清理策略)
  - [`(RunId, RunAttempt, CsvFilename)` 不变式](#runid-runattempt-csvfilename-不变式)
- [Session 生命周期](#session-生命周期)
- [自动 cleanup-on-failure](#自动-cleanup-on-failure)
- [手动 rollback 工作流（`RollbackD1.yml`）](#手动-rollback-工作流rollbackd1yml)
- ["重新运行失败任务"安全矩阵](#重新运行失败任务安全矩阵)
- [直接 CLI 使用](#直接-cli-使用)
  - [事故响应工具（一次性脚本）](#事故响应工具一次性脚本)
  - [手动标记 session 为已提交](#手动标记-session-为已提交)
- [已退役 audit 表取证](#已退役-audit-表取证)
- [漂移处理](#漂移处理)
  - [ADR-009 漂移诊断与受保护 apply](#adr-009-漂移诊断与受保护-apply)
- [Schema 迁移](#schema-迁移)
- [Pending 模式（当前默认）](#pending-模式当前默认)
  - [Pending 状态机](#pending-状态机)
  - [清理调度矩阵（Phase 3）](#清理调度矩阵phase-3)
  - [Pending 模式指标（`pending_session_verify`）](#pending-模式指标pending_session_verify)
  - [邮件 Pending 模式验证 + 健康快照](#邮件-pending-模式验证--健康快照)
  - [告警 + 暂停（`.publish-config.yml`）— ADR-006 PR-D](#告警--暂停publish-configyml-adr-006-pr-d)
  - [操作员恢复 SOP](#操作员恢复-sop)
- [验证手册（dev 分支 — Phase 3，6 步）](#验证手册dev-分支--phase-36-步)
- [文件索引](#文件索引)
- [Appendix A — 已退役遗留 audit 回退](#appendix-a--已退役遗留-audit-回退)
  - [A.1 时间线](#a1-时间线)
  - [A.2 "废弃"在实践中的含义](#a2-废弃在实践中的含义)

## 摘要

- **运行失败？** 无需操作。`cleanup-on-failure` 任务会在 `DailyIngestion` / `AdHocIngestion` 上自动运行，撤销该次运行的未提交 D1 写入。
- **需要手动清理？** 运行 `Rollback D1 Session` 工作流，先设 `dry_run=true` 预览，然后再以 `dry_run=false` 重新运行。
- **找不到 session_id？** 传入 `run_id` + `attempt`（失败运行的 GitHub 标识）— rollback CLI 的首选查找路径会找到该运行中 `ReportSessions` 行仍带有其 `RunId`/`RunAttempt` 的每个 session。`session_id` 为空时，RollbackD1 工作流还需要提供 `run_started_at`。`run_started_at` 仍可作为回退时间窗口扫描：未设置 `--include-orphaned` 时，仅在 `session_id` / `run_id` 都没有找到 session 时使用，并只保留该运行的 session（`RunId` 为空的 session 会被跳过；请用 `session_id` 指定它们）。`--include-orphaned` 让扫描无条件执行且不过滤（遗留的扫描改为可选，以避免误伤兄弟 session）。
- **跨日拒绝：** CLI 会拒绝任何 `DateTimeCreated` 早于 `--run-started-at` 超过一小时的候选 session。这防止了 2026-05-08 事件类型——一个过期的 `--session-id` 意外指向了前一天的 session。传入 `--force` 可覆盖。
- **成功运行受保护。** 任何标记为 `Status='committed'` 的 session 在未设置 `force=true` 时拒绝回滚。如果 crash 在 status flip 后留下 pending-table 残留，`db_resume_finalizing_session` / `db_commit_session_history` 只清理残留，不会重跑正式表 upsert。
- **过期 session 定时任务：** [`StaleSessionCleanup.yml`](../../../../.github/workflows/StaleSessionCleanup.yml) 每天 UTC 02:00 运行，清理任何停留在 `in_progress` 超过 48 小时的 session，标记为 `FailureReason='stale_timeout'`。同一任务现在还调用 `apps.cli.db.sweep_claim_stages` 清理 Phase-1 中在 MovieClaim Durable Object 上孤立的 `staged_complete{}` 条目（默认截止 6h，服务器端下限 ≥ 1h）。其 90 天配置快照保留删除仅针对 Operations D1：定时运行，以及手动 `all` 或 `operations` apply 运行会执行删除；手动 `history` 和 `reports` 范围仅预览快照过期情况，不会变更 Operations D1。
- **MovieClaim 跨 session rollback 安全性（Phase 1）：** 详情页完成状态现在在 MovieClaim DO 上按 session 暂存，然后再进入永久的 `completed_committed[]` 列表。`apps.cli.db.commit_session` 在成功时提升暂存状态；`apps.cli.db.rollback` 在 DB 回滚完成后，对回滚未失败的 session 调用 `rollback_staged_movies`（总共最多尝试 3 次，`--claim-rollback-attempts`；仅在 `--apply` 且未设 `--no-claim-rollback` 时）。一个失败的对等 session 不再阻止另一个 session 对同一 href 的临时重试——只有 `completed_committed[]` 才有阻止效果。参见 [`docs/handbook/zh/self-hoster/proxy-coordinator.md` §15.2](../../zh/self-hoster/proxy-coordinator.md) 了解协议及 `JAVDB_AutoSpider.wiki/Cross-Runner-State.md` §2.3 了解运行时语义。

在判断 rollback 是否安全之前，如需结构化建议，可运行 ADR-026 诊断助手：

```bash
python3 -m apps.cli.ops.diagnose_run --run-id <run_id> --attempt <attempt> --session-id <session_id> --workflow-result failure --json
```

该助手是只读的，不能替代 rollback 安全矩阵。

ADR-026 remediation proposal 可能会指向本 rollback SOP，但它们不能替代安全矩阵。`approved` 状态的 proposal 表示 operator 接受了该建议；这并不意味着 rollback 已经执行，也不意味着 rollback CLI 可以跳过自身的检查。

---

## D1 Recovery Outbox

ADR-010 新增 `reports/D1/d1_recovery_outbox.jsonl`，用于记录安全、可恢复的 D1 写入失败。

- **D1 行为：** 在 `STORAGE_BACKEND=d1` 中，进入 outbox 仅用于诊断：原写入仍然失败。
- **Dual 行为：** 在 `STORAGE_BACKEND=dual` 中，安全操作可以进入恢复队列，但相关 session 在 `history:SESSION_ID` ordering key 清空前不能提交。
- **失败语义：** 如果 outbox 事件本身无法可靠写入，原写入或 commit 仍然失败。
- **Dead-letter 阻塞：** dead-lettered 工作同样会阻断对应 ordering key。

这种"仅诊断但会阻塞提交"的行为，是 ADR-042 写入分类边界在运维侧的体现：一条 recovery 记录可以**阻塞**一次权威提交，但永远不会把失败的写入**升级**为成功。详见 [ADR-042](../../../design/_archive/ADR-042-D1-Atomic-Commit-Boundaries/ADR-042-d1-atomic-commit-boundaries.zh.md)。

检查待恢复工作：

```bash
python3 -m apps.cli.db.d1_recovery inspect
```

重放单个 ordering key：

```bash
python3 -m apps.cli.db.d1_recovery replay --ordering-key 'history:SESSION_ID'
```

重放所有非 dead-lettered key：

```bash
python3 -m apps.cli.db.d1_recovery replay --all
```

压缩已重放工作：

```bash
python3 -m apps.cli.db.d1_recovery compact
```

### 日志并发与持久性边界

仅当所有本地生产者和压缩器都通过受支持的 recovery helper 或 recovery CLI
操作时，恢复 outbox 才支持并发。`append_event` 和压缩会在稳定的 sidecar
`d1_recovery_outbox.jsonl.lock` 上取得排他的 POSIX advisory lock；压缩从读取
活动文件快照开始，一直持有锁到追加已处理历史并替换活动文件完成。只有在 JSONL
数据已 flush 并同步到磁盘后，成功的追加才会被确认；因此已确认的 queued 事件不会
被受支持的并发压缩遗漏，并会继续阻塞其 ordering key。

该边界针对具备可靠 POSIX `flock`、原子 rename 以及文件/目录同步能力的单个
outbox 文件系统（受支持的 macOS 与 GitHub Actions Linux 本地文件系统）。它不会
把不同 runner 的文件系统变成一个共享日志。replay 或压缩运行时，不要编辑、覆盖
复制或截断任一 JSONL；应使用 recovery CLI。读取者可能看到替换前或替换后的完整
活动日志，但不会看到部分写入的替换内容。在没有 `flock` 的平台（Windows）上，
helper 改用单字节 `msvcrt` 范围锁锁定同一 sidecar，并跳过目录同步；该平台不在
上述受支持边界内。两种锁原语都不可用的平台会拒绝追加。

如果进程在替换活动文件之前中断，pending work 会保留在活动日志中，且不会被报告为
replayed。中断的压缩可能在已处理历史中留下重复的已完成记录；应检查活动 outbox
并通过 CLI 恢复，不要删除日志数据。

### Startup Replay

`D1_STARTUP_REPLAY_ENABLED=1` 会在进程首次打开 D1 或 Dual 连接时清空非 dead-lettered 的恢复工作。自动 startup replay 受 `D1_STARTUP_REPLAY_MAX_ORDERING_KEYS`（默认 `25`）和 `D1_STARTUP_REPLAY_MAX_EVENTS_PER_KEY`（默认 `100`）限制。同一行为也可以手动运行：

```bash
python3 -m apps.cli.db.d1_recovery startup-drain
```

Startup replay 是显式开启且受 outbox 状态约束的。如果 replay 将事件写入 `dead_lettered`，保持 workflow 停止，检查该 ordering key，并在重试 session commit 前修复或放弃该事件。

## 瞬时 D1 故障处理（熔断器）

ADR-056 为每个 D1 数据库连接按端点 URL 加装独立熔断器。熔断器可吸收短暂的 5xx 故障而不使运行崩溃，并在 D1 未能在配置的时间窗口内恢复时快速失败。

**触发条件：**
- 每个 D1 数据库（以 endpoint URL 为键）拥有独立的熔断器。
- 连续 `D1_BREAKER_TRIP_THRESHOLD`（默认 `3`）次瞬时 5xx 响应会将熔断器置为 **OPEN**。
- 永久性错误（不可重试的状态码）不计入计数，直接透传。

**OPEN 期间 — 暂停、探活、恢复：**
- 该数据库的所有 D1 调用方暂停并等待。
- 一个选举产生的探活器每隔 `D1_BREAKER_PROBE_INTERVAL_SEC`（默认 `5.0` 秒）发出一次 `SELECT 1` 健康检查。
- `D1_BREAKER_HALF_OPEN_SUCCESSES`（默认 `1`）次成功探活后，熔断器关闭，所有等待的调用方自动恢复。

**超时后快速失败：**
- 如果 D1 在 `D1_BREAKER_MAX_OPEN_SEC`（默认 `900` 秒 / 15 分钟）内未恢复，熔断器抛出终止性错误 `D1CircuitOpenError`。
- 该错误会使运行崩溃并进入已有的 `cleanup-on-failure` 回滚流程——终止语义与之前完全一致，只是对短暂故障更具韧性。
- `D1CircuitOpenError` 刻意**不**继承自 `D1TransientError`，因此会绕过 recovery outbox，不会加剧 [BFR-020](../../../design/BFR-020-D1-Recovery-Outbox-Replay-After-Rollback/BFR-020-d1-recovery-outbox-replay-after-rollback.zh.md) 问题。
- 一次性运行（spider / CLI / Actions）在终止性抛错时直接退出，因此熔断器在那里实际上是永久终止——即预期的快速失败。而长期存活的进程（例如运行在 D1 上的 `apps/api` 后端）会在抛错后继续存活：其缓存的熔断器会在再经过一个 `D1_BREAKER_MAX_OPEN_SEC` 冷却期后自动 re-arm 回 CLOSED，从而重试已恢复的 D1，而不是让进程自锁直到重启。

**运维说明 — recovery/cleanup 工作流：**
`RollbackD1.yml`、`StaleSessionCleanup.yml` 以及 DailyIngestion 的 `cleanup-on-failure` 步骤从 repository variable `D1_BREAKER_MAX_OPEN_SEC_RECOVERY` 读取并设置 `D1_BREAKER_MAX_OPEN_SEC`（默认 `120` 秒），以便失败运行尽快暴露。摄取任务保持默认的 900 秒（其窗口余量为 6 小时）。

**环境变量：**

| 环境变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `D1_CIRCUIT_BREAKER_ENABLED` | `bool` | `true` | 总开关（由 `_env_bool` 解析；接受 `1`/`true`/`yes`/`on`）。在熔断器构造时读取；设为 `false` 可完全禁用。 |
| `D1_BREAKER_TRIP_THRESHOLD` | `int` | `3` | 触发 OPEN 所需的连续瞬时 5xx 响应次数。 |
| `D1_BREAKER_PROBE_INTERVAL_SEC` | `float` | `5.0` | OPEN 期间 `SELECT 1` 健康检查探活的间隔秒数。 |
| `D1_BREAKER_MAX_OPEN_SEC` | `int` | `900` | 熔断器保持 OPEN 的最长秒数，超时后抛出 `D1CircuitOpenError`（15 分钟）。recovery/cleanup 工作流通过 `D1_BREAKER_MAX_OPEN_SEC_RECOVERY` 将此值覆盖为 `120`。 |
| `D1_BREAKER_HALF_OPEN_SUCCESSES` | `int` | `1` | 关闭熔断器并恢复正常流量所需的成功探活次数。 |
| `D1_INTERNAL_ERROR_FLOOR_SEC` | `float` | `2.0` | D1 code-7500 内部错误内层重试退避的最小延迟（秒）。 |

设计原理参见 [ADR-056](../../../design/ADR-056-D1-Transport-Circuit-Breaker/ADR-056-d1-transport-circuit-breaker.zh.md)；recovery outbox 交互参见 [BFR-020](../../../design/BFR-020-D1-Recovery-Outbox-Replay-After-Rollback/BFR-020-d1-recovery-outbox-replay-after-rollback.zh.md)。

## 策略概要（仅 Pending）

原始 X3 audit 混合方案在 `.cursor/plans/d1_workflow_rollback_plan_*.plan.md` 中保留供参考；Phase 3（`.cursor/plans/ingestion_perfect_rollback_2152bae2.plan.md`）在其之上叠加了 Pending 写入路径——该路径现在是 `MovieHistory` / `TorrentHistory` 的**默认**方式。每个表以最低代价的方式进行回滚：

| 表族 | 回滚技术 | Schema 新增 |
|---|---|---|
| `ReportMovies`, `ReportTorrents`, `ReportSessions`, `SpiderStats`, `UploaderStats`, `PikpakStats` | 按 `SessionId` 级联删除（这四个 FK 子表声明了 `REFERENCES ReportSessions(Id)`）；拒绝删除 `Status='committed'` 的 `ReportSessions` 行 | `ReportSessions.Status TEXT DEFAULT 'in_progress'`；成功提交时会写入 `CommittedAt TEXT`；Phase 3 新增 `WriteMode` 和 `Status` 的 `finalizing` 值 |
| `MovieHistory`, `TorrentHistory`（Pending 模式 — Phase 3 默认） | 所有写入先暂存到 `PendingMovie/TorrentHistoryWrites`；提交时一次性重算派生字段并 UPSERT 到正式表；回滚时对 `Status='in_progress'` 的行执行 `DELETE`，对 `Status='finalizing'` 的行执行 `db_resume_finalizing_session`。无需 audit 重放。 | `PendingMovieHistoryWrites` 和 `PendingTorrentHistoryWrites` 表（各含显式应用生成的雪花 `Seq`、`ApplyState`、`SessionId` / `RunId` / `RunAttempt`） |
| `MovieHistory`, `TorrentHistory`（已退役 audit 回退） | 已由 ADR-005 退役。`JAVDB_HISTORY_WRITE_MODE=audit` 不再启用 audit replay；会降级为 pending。 | Audit 表和 archive/cleanup 工具已删除。 |
| `DedupRecords`, `InventoryAlignNoExactMatch` | 删除按 session 范围划定的行。`DedupRecords` 的软删除/孤立更新会先将其前像快照到 `DedupRecordsRollback_<session_id>`，因此回滚可恢复已有行并删除失败 session 创建的行 | 每个表上的 `SessionId`；按 session 的 `DedupRecordsRollback_<session_id>` 备份表 |
| `RcloneInventory` | 按 session 暂存表 → 原子 D1 批量交换。失败的扫描丢弃暂存表；正式表永远不会看到半写入的扫描 | `RcloneInventoryStaging_<session_id>`（每次运行创建/丢弃） |
| `PipelineEvent`, `RunEventSummary`, `RunEventSummaryAppliedEvent`, `ParseRunFieldFill`, `OpsIncidents`, `AcquisitionOutcome`, `EmailNotificationHistory`, `PikpakHistory` | **不回滚**——其 session id 是*溯源*信息，而非归属指针。把回滚级联进这些表是 bug：会丢掉失败运行自身的记录，或让一个仍存活的外部资源与其跟踪器脱节。`PipelineEvent`（ADR-036）记录的正是 `SessionFailed` 事件本身；`RunEventSummary` 及其 `RunEventSummaryAppliedEvent` 幂等账本均为可 replay-rebuild 的投影；`ParseRunFieldFill` 是 ADR-035 在 Pending→Commit 路径之外的 enrichment；`OpsIncidents` 是该运行自身的失败诊断；`AcquisitionOutcome`（ADR-033 D10——*绕过 session/rollback*）以 `qb_hash` 为键，种子真实存在于 qB 中,reconcile 循环必须持续跟踪它；`EmailNotificationHistory` 记录真实发出的邮件；`PikpakHistory` 记录真实发生的 PikPak 任务和 qB 删除（含文件），包括跟踪仍在运行的 PikPak 任务和已暂停 qB 种子的 `submitted` 行（不要手动删除这些行）。它们都对 `ReportSessions` 没有 FK，因此永远不会触发 `foreign_key_check` 违规。覆盖守卫 `tests/unit/test_rollback_table_coverage.py` 会强制每个新增的 session 标记表归入本行或某一级联行 | `*.session_id` / `*.SessionId`（仅作溯源） |

### 为什么 history 需要 audit 表？*（仅历史背景）*

`MovieHistory` 和 `TorrentHistory` 是 upsert 操作（一行可能在多次运行中被多次修改）。简单的 `DELETE WHERE SessionId=...` 是错误的——它会擦除其他运行正在正确维护的行。

Audit 表在每次写入*之前*捕获：

- `Action` — `INSERT`、`UPDATE` 或 `DELETE`
- `OldRowJson` — 之前行状态的完整 JSON 快照（用于 `UPDATE` / `DELETE`）
- `SessionId` — 执行更改的运行
- `RunId` / `RunAttempt`（2026-05-08 新增）— 拥有该 audit 行的 GitHub Actions 工作流运行，这样即使 `ReportSessions` 行缺失，rollback 也能按运行标识寻址。

按反向 `Id` 顺序（最高优先）重放这些记录，可以干净地撤销单个 session 所做的每项更改，同时保留其他 session 最后修改的行不变（记录为 `drift_skipped`）。

ADR-005 已淘汰这种方式：Pending 写入路径在提交时于单个事务内重算派生字段，消除了逐次变更 audit 追踪的需要。Audit 表和 replay path 已不属于当前 schema。

### SessionId 生成（2026-05-08+）

`ReportSessions.Id` **不再**由各后端的 AUTOINCREMENT 计数器分配。应用层通过 [`generate_session_id()`](../../../../javdb/storage/db/_db_session.py) 自行生成 id：

```python
# Format: YYYYMMDDTHHMMSS.ffffffZ-TTTT-SSSS
# (UTC, microsecond precision, per-process random 16-bit tag, monotonic 16-bit counter)
dt = datetime.fromtimestamp(us / 1_000_000, tz=timezone.utc)
ts = dt.strftime("%Y%m%dT%H%M%S") + f".{us % 1_000_000:06d}Z"
candidate = f"{ts}-{tag_hex}-{counter:04x}"
```

同一 TEXT id 在两个后端显式 INSERT。原因：

- 在 `STORAGE_BACKEND=dual` 模式下，SQLite 和 D1 各自维护自己的 AUTOINCREMENT 计数器；过去任何不对称的 INSERT（一侧提交，另一侧失败）会使它们永久失同步。
- `DualCursor.lastrowid` 返回游标包装的那个后端的值。将其作为下游表的 `SessionId` 信任正是导致 2026-05-08 事件的原因：SQLite 侧分配了 `Id=332`，但在 D1 上 `Id=332` 是来自 2026-05-07 工作流的过期行，而 spider 将其 history 写入标记为 `SessionId=332`。Rollback CLI 随后看到跨越 35 小时的 145 条 audit 行，并拒绝回滚大部分，标记为漂移。
- 参见 [`javdb/migrations/d1/2026_05_08_sessionid_decouple.md`](../../../../javdb/migrations/d1/2026_05_08_sessionid_decouple.md) 了解迁移详情。

[`javdb/storage/dual_connection.py`](../../../../javdb/storage/dual_connection.py) 中的守卫（`DualCursor.for_write`）在任何未来代码路径尝试 INSERT 到受保护表（`APPLICATION_GENERATED_ID_TABLES`）且未提供显式 Id 而两个后端对 `lastrowid` 存在分歧时，将抛出 `DualWriteIdMismatchError`。

### Rollback CLI 查找优先级

CLI（[`apps/cli/db/rollback.py`](../../../../apps/cli/db/rollback.py)）按顺序遍历三个来源，合并结果：

1. **`--session-id`**（最精确）。仅针对该 session，除非设置了 `--include-orphaned`，否则**不会扩展**为窗口扫描。
2. **`--run-id` + `--attempt`**（运行感知查找的首选路径）。调用 `db_find_sessions_by_run` 查询 `ReportSessions`。
3. **`--run-started-at` 窗口扫描**（遗留回退）。仅在设置了 `--include-orphaned` 时或其他来源未产生任何 session id 时才使用。在这一隐式回退中，若提供了 `--run-id`，仅针对窗口内 `RunId` 与本次运行一致（若提供 `--attempt` 则也需一致）的 session——它在按运行查找悄然失败时重新找回本次运行自己的 session。并发运行的 session 和 `RunId` 为空的 session（未设置 `GITHUB_RUN_ID` 时创建，例如本地运行）会被跳过；请用 `--session-id` 或 `--include-orphaned` 指定它们。这与 `commit_session` 采用的“只认本运行 RunId”规则一致。`--include-orphaned` 保留不过滤的窗口扫描。

跨日完整性过滤：每个候选 session 的 `DateTimeCreated` 都与 `--run-started-at` 进行比对。早于 `run_started_at - 1h` 的 session 将被拒绝（`exit code 2`），除非传入 `--force`。

### 提交时的 Pending 清理

一旦 `db_mark_session_committed` 或 `db_finish_commit_session` 将 session 翻转为 `Status='committed'`，它也会写入 `CommittedAt` 供耗时统计使用，rollback CLI 将拒绝回滚它（除非使用 `--force`）。如果 crash 在 status flip 后留下 pending-table 行，committed-session 分支只删除 pending-table 残留，不会重跑正式表 upsert。

对于有意使用的 `drop_pending` commit：

- 必须先通过 history 存储边界删除两个暂存 history 表族，再通过 reports 存储边界将 `ReportSessions` 标记为 committed。
- 支持 D1 的连接会将这两条删除作为同一个 history batch 提交；若删除失败，reports 状态保持不变，可以重试同一 session。
- 在非严格 dual 模式下，该权威 history batch 新记录的 D1 失败会中止本地镜像事务并拒绝 reports 状态转换。
- 在 D1-only 和 dual 模式下，传输重试后返回的 history 删除响应同样 fail closed：首次尝试可能已经提交，因此精确删除计数未知。reports 保持合法预状态，SQLite history 事务回滚。后续显式重试可通过 session 范围的无操作 D1 删除收敛镜像，并报告其自身真实的 `pending_dropped: 0`；它不能恢复上次调用丢失的计数。普通有效响应的删除仍报告权威 D1 计数。session 已 committed 后，重放会保留晚到 Pending 行与原始提交时间。
- history 删除成功后，`commit_session` 还要求 reports 状态转换写入权威 D1。新记录的 reports D1 失败会把 SQLite 状态更新回滚至 `in_progress` 或 `finalizing`；重试会看到已删除的 history 行，执行限定 session 的无操作删除，然后再次尝试 reports 转换。
- 在 D1 或 dual 模式下，SQLite 仅是镜像，绝不能作为此决定的权威来源。

### 冒烟测试清理策略

`TestIngestion.yml` 在每次 push/PR 时运行 spider，并且**必须**执行完整的双写路径（否则它无法在达到生产环境 DailyIngestion / AdHocIngestion 运行之前捕获 D1 / SQLite 漂移、schema 迁移回归、`DualWriteIdMismatchError` 触发等问题）。为防止模拟行在生产中累积，每次 TestIngestion 运行都配有保证的清理：

* **Spider 以双写模式运行**（与生产相同的 `STORAGE_BACKEND` / `STORAGE_MODE`）。它**不会**自动提交——spider 入口点从不调用 `db_mark_session_committed`，所以它创建的所有 session 保持 `Status='in_progress'`。
* **`always()` 运行的清理步骤**在任务末尾调用 `apps.cli.db.rollback --run-id $GITHUB_RUN_ID --attempt $GITHUB_RUN_ATTEMPT --run-started-at "$RUN_STARTED_AT" --scope all --failure-reason "$ROLLBACK_REASON" --apply`。Rollback CLI 使用 `(RunId, RunAttempt)` 查询找到该运行创建的每个兄弟 session（TestIngestion 同时运行 Daily 和 AdHoc spider，各自有不同的 CSV → 不同的 session，一起回滚），并删除 pending 行或恢复 finalizing session。只有该查询没有结果时，才会执行 `--run-started-at` 窗口回退，且只保留本次运行自己的 session（`RunId` 为空的 session 会被跳过）。
* **验证步骤**在 rollback 之后运行（同样 `always()`），如果当前表里仍有标记为此 `(RunId, RunAttempt)` 的未解决行，则**使工作流失败**。残留行意味着 rollback 机制存在 bug；快速暴露正是 TestIngestion 的意义所在。

`config_helper.py` 中的 `JAVDB_FORBID_DB_WRITES=1` 终止开关（`db_writes_forbidden()` → 强制 `storage_backend='sqlite'` / `storage_mode='csv'`，加上 `db_create_report_session` 内部的 `RuntimeError` 守卫）仍可作为可选基础设施，供确实需要零数据库执行的任何单元测试或本地脚本使用。**TestIngestion 不启用它**，因为这样做会跳过冒烟测试应该验证的 D1 / 双写代码路径。

### `(RunId, RunAttempt, CsvFilename)` 不变式

`ReportSessions(RunId, RunAttempt, CsvFilename) WHERE Status='in_progress' AND RunId IS NOT NULL` 上的部分唯一索引 `uq_reportsessions_runidentity_csv` 在数据库层强制执行真正的不变式：**同一工作流运行中不能有两个进行中的 session 共享相同的 CSV**。任何尝试双重 INSERT 的路径（重入、双写 `lastrowid` 漂移、手动 SQL）将因 `sqlite3.IntegrityError` 而失败。已解决的（committed/failed）session 被有意排除，以便同一 CSV 可以在未来的尝试中重新摄取；`RunId IS NULL` 的遗留行也为向后兼容而排除。应用层辅助函数 `db_find_in_progress_session_ids_for_run_csv` 现在是纵深防御——它在 INSERT 之前输出结构化错误消息，并覆盖索引有意跳过的本地开发 `RunId IS NULL` 情况。同一 `(RunId, RunAttempt)` 中具有**不同 CSV 文件名**的兄弟 session 完全合法（DailyIngestion 依次运行 TodayTitle spider 和 AdHoc URL spider）；`cleanup-on-failure` 通过 `--run-id` 一起回滚所有兄弟。

---

## Session 生命周期

```text
db_create_report_session()       →  Status='in_progress'  (every D1 write tagged)
              │
              ▼
       (workflow runs)
              │
       ┌──────┴──────┐
       │             │
   success        failure
       │             │
       ▼             ▼
 db_mark_session_   db_rollback_session()
 committed()        ├─ Status='failed' (non-committed)
       │            ├─ DELETE … WHERE SessionId=?
       ▼            ├─ DELETE Pending*HistoryWrites (finalizing → resume)
  Status='committed' └─ DROP staging table
```

- cleanup-on-failure / RollbackD1 会回滚 `Status='in_progress'` 的 session，把 pending 模式下 `finalizing` 的 session 续提交为 `committed`，只有加 `--force` 才会处理 `committed` 的 session。
- `Status='committed'` 的行不可变（`db_rollback_session` 在未设置 `force=True` 时抛出 `ValueError`）。
- `Status='failed'` 是调试面包屑——对于未提交的 session，`db_rollback_session` 在执行删除*之前*设置此状态，以便部分失败的 rollback 将行保留在可识别的状态供后续跟进。

---

## 自动 cleanup-on-failure

每个摄取工作流现在都有一个任务：

```yaml
cleanup-on-failure:
  needs: [setup, run-pipeline]
  if: ${{ always() && needs.setup.outputs.paused != 'true' && (needs.run-pipeline.result == 'failure' || needs.run-pipeline.result == 'cancelled') }}
  steps:
    - name: Roll back uncommitted D1 writes
      run: |
        python3 -m apps.cli.db.rollback \
          --run-id "${{ github.run_id }}" \
          --attempt "${{ github.run_attempt }}" \
          --run-started-at "${{ needs.setup.outputs.pipeline_workflow_run_started_at }}" \
          --scope all \
          --apply \
          --session-id "${{ needs.run-pipeline.outputs.session_id }}"   # if known
```

功能说明：

1. 确定目标 session。先使用 `--session-id` 和 `--run-id`。设置了 `--include-orphaned`，或这两者都没有找到 session 时，才扫描 `--run-started-at` 窗口（`Status='in_progress'` 且 `DateTimeCreated >= run_started_at`），因此未设置 `--include-orphaned` 时，显式的 `--session-id` 不会与窗口结果合并。在这一隐式回退中，`--run-id` 只保留 `RunId` 与本次运行一致（若提供 `--attempt` 则也需一致）的 session；并发运行的 session 和 `RunId` 为空的 session（未设置 `GITHUB_RUN_ID` 时创建，例如本地运行）会被跳过——请用 `--session-id` 或 `--include-orphaned` 指定它们。设置 `--include-orphaned` 时，总是扫描窗口，结果与显式目标合并，且不按运行身份过滤——`--apply` 前请先用 `--dry-run` 预览。
2. 对每个 session 执行 rollback 编排（reports → operations → history）。
3. 在删除各 `in_progress` session 的行之前，先将其标记为 `Status='failed'`（附 `FailureReason`）；pending 模式下 `finalizing` 的 session 则改为续提交为 `committed`。
4. 上传 `logs/rollback.log`（制品名：`rollback-log`，保留期：14 天）。

如果 spider 在 `db_create_report_session` 返回 id 之前就失败了，session 行仍可能已经存在：INSERT 可能在后续步骤失败前到达 D1，而 D1 回滚无法撤销已生效的请求。该行带有本次运行的 `RunId`，因此 `--run-id` 查找通常会找到并回滚它，但也可能漏掉（例如 dual 模式下 D1 读取失败会退回 SQLite，而没有目标时 CLI 以 0 退出）。只有该查找没有结果时才会执行窗口回退；提供 `--run-id` 时它只重新找回本次运行自己在窗口内的 session（用于覆盖按运行查找悄然失败的情况），`RunId` 为空的 session 需要用 `--session-id` 或 `--include-orphaned` 指定。请查看 `rollback.log`，并在 D1 上确认本次运行的 `RunId`/`RunAttempt` 没有遗留 `in_progress` 的 session。

> **安全保证：** cleanup 任务上传独立的 `rollback-log` 制品，且不会接触 `Status='committed'` 的 session，因此同时成功的并行运行不会受到干扰，操作员可以可靠地找到 rollback 证据。

配套的**标记 session 为已提交**步骤在 `run-pipeline` 成功路径末尾运行（`if: ${{ success() }}`），在 `spider`、`qb_uploader`、`qb_file_filter`、`pikpak_bridge` 和 `dedup` 依次完成后。可选的 `qb_file_filter` / `pikpak_bridge` / `dedup` 步骤保持 `continue-on-error: true`，因此它们的失败不会阻止 session 在必需步骤（`spider`、`qb_uploader`）成功后被保护。它们的结果仍会进入运行邮件，而运行本身保持绿色：

- `pikpak_bridge` 步骤失败（exit 1 = 系统性故障）时，邮件标记为 `FAILED`。
- `qb_file_filter` 或 `dedup` 步骤失败（非零退出）时，邮件主题为 `⚠ DEGRADED`，并在开头注明失败的步骤。
- 无可过滤内容、无待处理记录或租约被其他运行持有时退出码为 0，仍为 `✓ SUCCESS`。

---

## 手动 rollback 工作流（`RollbackD1.yml`）

用于事故响应、临时清理或回滚你已知的特定 session，从 Actions 标签页分发 **Rollback D1 Session** 工作流。

**输入参数：**

| 输入 | 默认值 | 说明 |
|---|---|---|
| `session_id` | （空） | 传入 `ReportSessions.Id` 以包含特定运行。 |
| `run_id`, `attempt` | （空） | 以 `--run-id` / `--attempt` 传给 CLI：查找该运行中 `ReportSessions` 行仍带有其 `RunId` 的 session，并将 `run_started_at` 窗口回退限定为该运行。 |
| `run_started_at` | （空） | ISO 时间戳下界；仅当 `session_id` 和 `run_id` 都没有找到 session 时，才扫描该窗口内进行中的 session（提供 `run_id` 时只保留属于该运行的 session；`RunId` 为空的 session 会被跳过）。不会与显式的 `session_id` 合并；本 workflow 不传 `--include-orphaned`。 |
| `scope` | `all` | `all`、`reports`、`operations`、`history` 之一。 |
| `dry_run` | `true` | **务必先预览。** |
| `force` | `false` | 仅在确实需要回滚 `Status='committed'` 的 session 时设置。会记录 `::warning::`。 |
| `log_level` | `INFO` | `DEBUG` 在调试 rollback 时有用。 |
| `runner` | `self-hosted` | 对仅 SQLite 的 CF 托管运行使用 `ubuntu-latest`。 |

**标准操作流程：**

```text
1. 打开 Actions → Rollback D1 Session → Run workflow。
2. 填入以下之一：
   - session_id（首选——精确目标），或
   - run_started_at（例如 2026-05-04T19:30:00Z；该时间点之后
     所有 in_progress 的都会被回滚）。
3. 首次运行保持 dry_run=true。检查"Run rollback"步骤中的
   JSON 摘要及 rollback-log 制品。
4. 如果差异符合预期，以 dry_run=false 再次分发。
5. 通过 Actions 日志确认 drift_total=0（无并发运行漂移）。
   如果 drift_total>0，参见下方"漂移处理"。
```

该工作流的**并发组**为 `rollback-d1`，因此两个操作员不会意外并行运行 rollback。

---

## "重新运行失败任务"安全矩阵

GitHub 原生的**重新运行失败任务**按钮很方便，但仅在步骤幂等或在成功清理*之后*运行时才安全。点击前请参考此矩阵：

| Pipeline 步骤 | 可以直接重新运行？ | 原因 |
|---|---|---|
| `setup` | ✅ 是 | 纯配置引导；无 DB 写入。 |
| `run-pipeline` → 步骤 1（spider） | ⚠️ 仅在清理后 | Spider 将 `MovieHistory` / `TorrentHistory` 写入暂存到 Pending 表，并写入 `ReportSessions/Movies/Torrents`。不回滚就重新运行会创建重复 session 和双重写入。 |
| `run-pipeline` → 步骤 2（qb_uploader） | ⚠️ 仅在清理后 | 向 qBittorrent 添加种子（外部副作用）并写入按 `SessionId` 键控的 `UploaderStats`。不清理就会重新上传已添加的种子并产生重复统计行。 |
| `run-pipeline` → 步骤 2.5（qb_file_filter） | ✅ 是 | `continue-on-error: true`，幂等的 qB 暂停/删除操作。 |
| `run-pipeline` → 步骤 3（pikpak_bridge） | ⚠️ 仅在清理后 | 调用 PikPak API（外部副作用）并追加 `PikpakHistory` / `PikpakStats`。回滚会保留 `PikpakHistory`。重新运行是安全的：已转存到 PikPak 的种子已从 qB 删除，未完成的任务会通过其 `submitted` 行再次找到。 |
| `run-pipeline` → 步骤 4（rclone_dedup） | ✅ 基本安全 | `continue-on-error: true`；rclone purge 对已删除路径幂等（rclone 返回 `directory not found` 视为已清除，并以 WARNING 记录，但仅当 rclone 的每一条错误行都是 `directory not found` 时成立；执行器会先确认 `RCLONE_FOLDER_PATH` 在远程存在且是目录，不存在时不清除任何内容并以 exit 1 结束）。Rollback 现在恢复被失败 session 软删除的已有 `DedupRecords` 行并删除新创建的行。 |
| `Mark sessions as committed` | ✅ 是 | 幂等 UPDATE；第二次运行为空操作。 |
| `cleanup-on-failure` | ✅ 安全；请确认目标 | 只重跑这个 job 时，`run-pipeline` 保留上一次 attempt 的输出。如果上一次 attempt 输出了 `session_id`，重跑会把它作为 `--session-id` 传入，只选中这一个 session。`--run-id`/`--attempt` 查找和 `--run-started-at` 回退都使用*新的* `(RunId, RunAttempt)`，因此上一次 attempt 的其他 session（未输出 `session_id` 时则是全部 session）不会被选中，job 也可能以退出码 0 结束。重跑后请检查 `rollback.log`，再直接在 D1 上按上一次 attempt 的 `RunId` 和 `RunAttempt` 查询 `in_progress`/`finalizing` session。如有残留，用 `run_id=<id>`、`attempt=<上一次 attempt>` 和 `run_started_at=<上一次 attempt 的开始时间或更早>`（或显式 `session_id`）运行 **Rollback D1 Session**，先 dry-run。若 `run_started_at` 更晚，跨日保护会拒绝早于它 1 小时以上创建的 session。 |
| `email-notification` / `commit-results` | ✅ 是 | 无 DB 写入。 |

**经验法则：** 如果重新运行失败任务会重新执行步骤 1、2 或 3，先运行 **Rollback D1 Session**（或等待自动 `cleanup-on-failure` 任务），*然后*再重新运行。

---

## 直接 CLI 使用

从开发者机器或 runner 上的终端会话操作时：

```bash
# 干运行预览（无 DB 写入）：
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001

# 应用 rollback：
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --apply

# 按 GitHub 运行标识回滚（首选——不需要 session id）：
python3 -m apps.cli.db.rollback --run-id 12345 --attempt 1 --apply

# 时间窗口扫描：只提供 --run-started-at 时即会执行（不按运行身份过滤）；
# --include-orphaned 会在提供了 --session-id/--run-id 时也扫描，并合并结果：
python3 -m apps.cli.db.rollback --run-started-at 2026-05-04T00:00:00Z --include-orphaned --apply

# 部分范围（仅 history：删除 Pending* 行，或恢复 finalizing session）：
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --scope history --apply

# 强制回滚已提交的 session（危险操作）：
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --force --apply

# 覆盖跨日拒绝以处理故意的历史 session：
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --run-started-at 2026-05-04T00:00:00Z --force --apply
```

**退出码：**

- `0` — 成功 / 干运行顺利完成
- `2` — 拒绝：session 为 `Status='committed'` 且未传入 `--force`，或在 `--no-auto-resume-finalizing` 下遇到 pending `finalizing` session（仅当 `--scope` 为 `reports`、`history` 或 `all` 时拒绝），或候选 session 早于 `--run-started-at` 超过 1 小时（跨日拒绝——传入 `--force` 覆盖），或 `--run-started-at` 无法解析
- `3` — 无法连接到 D1 / SQLite
- `4` — 部分失败或 rollback 漂移，或同一次运行中出现不同类型的拒绝（committed / `finalizing` 拒绝加上跨日拒绝）；检查 JSON 摘要和日志

CLI 在结束时打印 JSON 摘要，包含每个表的计数；可通过管道传给 `jq` 检查。漂移 / orphan_pruned 计数器也会追加到 `reports/D1/d1_drift.jsonl`，在 GitHub Actions 下还会写入 `$GITHUB_OUTPUT`，以便下游步骤和邮件通知做出响应。

### 事故响应工具（一次性脚本）

在罕见的 history 表损坏或需要 D1/SQLite 对账的情况下：

```bash
# 1. 从 D1 拉取每个业务表到本地 sqlite（默认干运行）：
python3 -m apps.cli.db.sync_d1_to_sqlite           # 报告将要更改的内容
python3 -m apps.cli.db.sync_d1_to_sqlite --apply   # 实际覆写 reports/*.db

# 已退役 audit cleanup/archive 脚本已由 ADR-005 PR-4 删除。
```

`sync_d1_to_sqlite` 是手动事故响应工具（不要接入定时任务）。定期的过期 session 清理存在于 [`StaleSessionCleanup.yml`](../../../../.github/workflows/StaleSessionCleanup.yml)，使用 [`apps.cli.db.cleanup_stale_in_progress`](../../../../apps/cli/db/cleanup_stale_in_progress.py)。

### 手动标记 session 为已提交

如果一个 session 确实成功了但工作流在非 DB 写入的后续步骤（例如邮件步骤）中终止，你可以手动翻转 `Status`：

```bash
python3 -m apps.cli.db.commit_session --session-id 20260504T193000.123456Z-0001-0001
```

`commit_session` 是幂等的，会忽略已提交的行。

---

## 已退役 audit 表取证

> Phase 4 契约：audit 表**仅用于历史 session 取证**。新 session 不会向其追加行——Pending 写入路径是默认方式。自 ADR-005 起这些表本身已被删除（参见[附录 A](#appendix-a--已退役遗留-audit-回退)），因此 audit 行只能在退役前的备份上查询；已退役的 `apps/cli/db/audit_archive.py` 定时任务曾每周一清理 > 30 天的数据。

`MovieHistoryAudit` 和 `TorrentHistoryAudit` 表已由 ADR-005 删除（migration `v14`）；`db_rollback_session` 不再重放或删除 audit 行。下面的 audit 查询只能针对退役前的备份执行。

```sql
-- session 20260504T193000.123456Z-0001-0001 对 MovieHistory 做了什么？
SELECT Id, TargetId, Action, DateTimeCreated, OldRowJson
FROM MovieHistoryAudit
WHERE SessionId = '20260504T193000.123456Z-0001-0001'
ORDER BY Id;

-- 所有仍待 rollback 的 session：
SELECT Id, ReportType, ReportDate, DateTimeCreated, Status
FROM ReportSessions
WHERE Status = 'in_progress'
ORDER BY DateTimeCreated;

-- 每个 session 的写入量（audit 行数）：
SELECT SessionId, COUNT(*) AS movie_changes
FROM MovieHistoryAudit
GROUP BY SessionId
ORDER BY movie_changes DESC;
```

`OldRowJson` 是写入前行状态的完整 JSON（列 → 值）。对于 `Action='INSERT'` 为 `NULL`（之前不存在）。对于 `UPDATE` 和 `DELETE`，它是 rollback 恢复时使用的前像。

---

## 漂移处理

已退役的 audit 重放在无法安全撤销某项更改（因为另一次运行随后触碰了同一行）时，会记录一个"漂移"事件。Pending 模式下的 history 回滚只删除本 session 的 `Pending*` 行（或恢复 `finalizing` session），不会报告漂移，因此 `drift_total` 预期保持为 `0`。历史上的原因：

- 在失败运行之后，一次并发摄取运行 upsert 了相同的 `MovieHistory.Href`。
- 手动 SQL 修复在 audit 行写入后更改了行的 `SessionId`。
- Audit 行引用的行已被另一次 rollback 删除。

当 `drift_total > 0` 时：

1. 阅读 rollback 日志中的警告行——它们包含表名和冲突行的 `Id`。
2. 判断并发运行的数据是否更新（通常是——保留漂移不变）。
3. 不要指望重新运行 `apps.cli.db.rollback --scope history --session-id <id> --apply` 能撤销并发运行：它只删除本 session 的 `Pending*` 行或恢复 `finalizing` session，不再重放 audit 行。

CLI 以退出码 `4` 退出以暴露部分失败，让操作员注意到。

### ADR-009 漂移诊断与受保护 apply

当 `pending_session_verify`、rollback 日志或邮件告警报告已提交 session 之后仍有 pending-table 残留时，使用 `drift_diagnose`。诊断模式默认只读：

```bash
python3 -m apps.cli.db.drift_diagnose --since 24
python3 -m apps.cli.db.drift_diagnose --since 24 --json
```

只有 `SAFE_TO_APPLY` 判定结果才允许手动 apply。apply 路径会在执行时重跑诊断，拒绝所有非 `SAFE_TO_APPLY` 状态，并且只能删除由以下谓词限定的孤立 pending 行：

```sql
SessionId = ? AND ApplyState = 'pending'
```

确认 session id 和当前判定结果后，运行：

```bash
python3 -m apps.cli.db.drift_diagnose --apply --session-id <SessionId>
```

- **禁止自动触发位置：** 不要从 GitHub Actions、邮件通知或告警处理代码自动调用 `--apply`。
- **可做的提示行为：** Actions 和邮件可以报告建议的操作员命令，但不得执行该命令。
- **必须人工执行：** 任何数据变更都必须保持手动，并由当前诊断结果和人工批准共同守卫。

---

## Schema 迁移

如果你从 X3 之前的版本升级，运行打包的迁移以添加新列和 audit 表（migration `v14` 之后已删除 audit 表）：

```bash
# 本地 SQLite——迁移在 db 初始化时自动执行（前向兼容 ALTER）。
python3 -m apps.cli.db.migration --backup

# Cloudflare D1——应用 SQL 包：
wrangler d1 execute history    --file=javdb/migrations/d1/2026_05_04_add_rollback_columns_history.sql
wrangler d1 execute reports    --file=javdb/migrations/d1/2026_05_04_add_rollback_columns_reports.sql
wrangler d1 execute operations --file=javdb/migrations/d1/2026_05_04_add_rollback_columns_operations.sql

# 2026-05-08 后续：添加 (RunId, RunAttempt, FailureReason) 列
# 以便 rollback 可以按 GitHub 运行标识寻址 session。参见
# javdb/migrations/d1/2026_05_08_sessionid_decouple.md 了解原因。
wrangler d1 execute reports --file=javdb/migrations/d1/2026_05_08_add_run_identity_columns_reports.sql
wrangler d1 execute history --file=javdb/migrations/d1/2026_05_08_add_run_identity_columns_history.sql
```

迁移后，`db.SCHEMA_VERSION == 14`。`init_db` 内部的 `_ensure_rollback_columns` 辅助函数会在后续启动时添加列（如果之前的迁移不完整）。

---

## Pending 模式（当前默认）

`ReportSessions.WriteMode`（2026-05-09 新增）选择 cleanup-on-failure 和过期 session 定时任务的调度路径。默认是 **`pending`**，ADR-005 已退役遗留 audit 路径。`JAVDB_HISTORY_WRITE_MODE=audit` 会作为遗留请求降级为 pending。参见[ADR-006](../../../design/_archive/ADR-006-Pending-Mode-Rollout/ADR-006-pending-mode-default-rollout.md)了解设计原理。

### Pending 状态机

```
in_progress ─(db_begin_finalize)─▶ finalizing ─(db_finish_commit)─▶ committed
     │                                  │
     │                                  └─(idempotent resume)─▶ finalizing ─▶ committed
     │
     └─(rollback DELETE pending)─▶ failed
```

- `db_stage_history_write` 写入 `PendingMovie/TorrentHistoryWrites` 而非 `MovieHistory` / `TorrentHistory`。
- `db_load_history_snapshot` 读取 `已提交的正式数据 + 当前 session 的 pending 覆盖层`，使进行中的进程始终能看到自己的写入而不污染其他并发 session。
- `db_commit_session_history` 遍历 session 中每个不同的 `Href`，按 `Href` 加锁，重算 `PerfectMatchIndicator` / `HiResIndicator`，UPSERT 正式行，最后 `DELETE` 每个已应用的 pending 行。
- `db_resume_finalizing_session` 是幂等的重入点：在 finalize 中途崩溃的工作流会被驱动到 `committed` 而非回滚。

### 清理调度矩阵（Phase 3）

| `WriteMode` | `Status` | Cleanup-on-failure 操作 | 过期 session 定时任务操作 |
|---|---|---|---|
| `pending` | `in_progress` | `DELETE FROM PendingMovie/TorrentHistoryWrites WHERE SessionId=?`，无 audit 重放 | 相同 |
| `pending` | `finalizing` | **`db_resume_finalizing_session`** 驱动 session 到 `committed`（默认 `--auto-resume-finalizing`） | 定时运行传入 `--no-resume-finalizing`：不恢复，报告为 `needs_manual_review`；手动 dispatch 仅在 `apply=true` 时恢复（默认 `apply=false` 为 dry-run）。永不回滚 |
| `pending` | `committed` | 拒绝——重新运行/重试跳过这些 | 跳过（仅 `in_progress`/`finalizing` 候选） |

### Pending 模式指标（`pending_session_verify`）

`apps.cli.db.commit_session`（每次 pending 模式提交）和 `apps.cli.db.rollback`（每次 pending 模式 rollback / 恢复）对其处理的每个 session 向 `reports/D1/d1_drift.jsonl` 发出一条 `pending_session_verify` JSONL 记录。字段：

- `session_id`、`run_id`、`run_attempt`、`write_mode`、`final_status`、`source`（`commit_session` 或 `rollback`）。
- `pending_staged_count`（该 session 进入 pending 表的总行数）。
- `pending_applied_count`（转换为正式数据的行数）。
- `pending_residual_count`（运行后仍为 `ApplyState='pending'` 的行——**必须为 0**）。
- `commit_attempts`（首次为 1；如果发生了 resume_commit 则 ≥ 2）。
- `commit_duration_ms`、`hrefs_processed`、`movies_upserted`、`torrents_upserted`、`torrents_deleted`。
- `derived_recompute_drift` + `derived_drift_samples`（仅在 `JAVDB_PENDING_SHADOW_AUDIT=1` 时填充——Phase 2 开关，在 Phase 3 中保持门控，以便在记录一个干净周后可以逐步减少比较）。
- `cleanup_path_mismatch_count`、`staged_claim_orphan_count`。MovieClaim 回滚失败不在此记录中；见[操作员恢复 SOP](#操作员恢复-sop) 中 `movie_claim_rollback_failures` 那一行。
- `stats_read_error`（提交 / 回滚校验器无法读取 pending 表统计时为 true；这表示数据不可用，不是确认无残留）。

同一文件还接收 `stale_session_cleanup` 和 `rollback_summary` 记录；下游消费者按 `kind` 过滤。

### 邮件 Pending 模式验证 + 健康快照

邮件步骤（[`javdb/integrations/notify/email.py`](../../../../javdb/integrations/notify/email.py)）现在读取 `reports/D1/d1_drift.jsonl`，限制为 `$GITHUB_RUN_ID` / `$GITHUB_RUN_ATTEMPT` 拥有的 `pending_session_verify` 记录，并渲染 **Pending Mode Verification** 正文块，列出每个 pending session 的计数。任何阈值违规会在行内标记（`[CRITICAL]` / `[ALERT]`）并在邮件主题前添加前缀：

- **软告警**（主题 `[PENDING-ALERT] (...)`）— `commit_attempts > Phase3_max`、`staged_claim_orphan_count > 0`、或 `final_status='finalizing'`。
- **严重告警**（主题 `[PENDING-PAUSE] (...)`，ADR-006 之前为 `[PENDING-ROLLBACK-AUTO]`）— `pending_residual_count > 0`、`derived_recompute_drift > 0`、`cleanup_path_mismatch_count > 0`、或 `stats_read_error=true`。同时触发下方的[告警 + 暂停](#告警--暂停publish-configyml-adr-006-pr-d)。

当 [`apps/cli/db/pending_health.py`](../../../../apps/cli/db/pending_health.py) 生成了 `reports/D1/pending_health_24h.json` 时，**健康快照**块跟随在每 session 表后面。DailyIngestion 和 AdHocIngestion 都在 `Run Email Notification` 之前调用此聚合器，使快照覆盖过去 24 小时的 pending session 以及过期定时任务的 resume 成功/失败。

Phase 2 阈值仍可通过环境变量 `JAVDB_PENDING_ALERT_PHASE=2` 使用——在 TestIngestion canary 预热期间有用。

### 告警 + 暂停（`.publish-config.yml`）— ADR-006 PR-D

DailyIngestion / AdHocIngestion 中的**严重** pending 告警会运行邮件任务中的 `Alert + pause on critical pending alert (ADR-006)` 步骤。它调用 [`apps/cli/db/pending_alert.py`](../../../../apps/cli/db/pending_alert.py)，写入（或延长）：

```yaml
# ADR-006 pause marker — written by apps/cli/db/pending_alert.py.
pipeline_paused_until: '2026-05-17T07:00:00+00:00'
pipeline_paused_reason: 'DailyIngestion run 12345: pending_residual_count=2 session=67890'
```

到 `.publish-config.yml`，然后提交 + 推送更改。**下一次**计划或手动分发的摄取运行会命中 `setup` job 新增的 `Pipeline pause gate (ADR-006)` 步骤，看到标记时间戳仍在未来时短路：每个下游 job（`run-pipeline`、`cleanup-on-failure`、`email-notification`、`commit-results`）都基于 `needs.setup.outputs.paused != 'true'` 跳过。workflow 干净退出，避免定时任务把整个 workflow 永久标记为失败。

**为什么用暂停而非回退？** 详见 [ADR-006](../../../design/_archive/ADR-006-Pending-Mode-Rollout/ADR-006-pending-mode-default-rollout.md) §D3：旧的 audit 自动回退把 Pending Mode 故障静默降级到一个"看起来工作但不对劲"的状态，移除了修复根因的压力。暂停强迫操作员看到事故并显式介入，事件永远可见。

窗口为 24 小时。恢复步骤：

1. 调查告警（根因记录在该运行的 `reports/D1/d1_drift.jsonl`）。
2. 修复底层 bug。
3. 从 `.publish-config.yml` 删除 `# ADR-006 pause marker` 整段（或 `git revert` 引擎暂停的自动提交）。
4. Commit + push。下一次运行正常拾起。

如果不动 marker，24 小时后自动过期，pipeline 自动恢复——但仅在根因验证已修复时才这么做，否则下次运行会再次触发同一告警。

### 操作员恢复 SOP

| 症状 | 查找内容 | 修复方法 |
|---|---|---|
| 邮件主题仅有 `[PENDING-ALERT]` | 正文中的 `commit_attempts`、`staged_claim_orphan_count` 或 finalizing 标志 | 检查 `reports/D1/d1_drift.jsonl`；通常是暂时性的（Worker 租约超时）。无自动操作。 |
| 邮件主题为 `[PENDING-PAUSE]`（ADR-006 之前为 `[PENDING-ROLLBACK-AUTO]`） | `pending_residual_count`、`derived_recompute_drift`、`cleanup_path_mismatch_count`、`stats_read_error` | Pipeline 已通过 `.publish-config.yml` 中的 `pipeline_paused_until` 暂停 24 小时。调查 `reports/D1/d1_drift.jsonl` 中的根因，修复后从 `.publish-config.yml` 删除 pause marker（或 `git revert` 自动提交）。让 marker 过期但不修根因只会让下次运行再次触发同一告警。 |
| StaleSessionCleanup 报告 session 为 `needs_manual_review` | 超过 `--max-age-hours` 的 `finalizing` pending session。定时任务**刻意不**恢复这类 session：恢复会把一份 ≥48 小时前的 payload 重放到正式表上，可能覆盖更晚的 run 已重爬的行 | 先检查冲突（见上方 `pending_residual_count > 0` 那一行），再逐个手动恢复：`python3 -m apps.cli.db.commit_session --session-id <id> --shadow-audit --log-level DEBUG`。不要图省事去 dispatch StaleSessionCleanup 并勾选 `apply` —— 它没有 session id 输入，会一次性恢复所有符合条件的过期 session（只有定时任务会传 `--no-resume-finalizing`），把你没做过冲突检查的那些一并重放。如果 3 次尝试仍失败，停下来调查：rollback CLI 无法放弃 `finalizing` session —— `python3 -m apps.cli.db.rollback --session-id <id> --no-auto-resume-finalizing --apply` 只会拒绝它（列入 `failed_sessions`，退出码 `2`），session 仍保持 `finalizing`。 |
| MovieClaim 回滚失败（`rollback-log` artifact 中的 `MovieClaim rollback gave up for session=…` ERROR 行；本地运行时为 `rollback_summary` 记录中 `movie_claim_rollback_failures` 非空 —— CI 不保留该记录） | Rollback CLI 无法连接到 MovieClaim coordinator | 检查 coordinator 健康状态；每日 StaleSessionCleanup 孤立清扫（UTC 02:00，清理超过 6 小时的暂存）会对账。 |
| 已提交 session 上 `pending_residual_count > 0` | 无法确认已应用的写入 —— **只能 drain，绝不能删** | ⚠ 绝对不要清除这些行。手动 `DELETE` 和对 `committed` session 调用 `db_commit_session_history` 走的都是 committed 分支，会删除 `ApplyState IN ('pending','applied')` 的行而**不做任何应用** —— 如果这些写入确实没落地，删除即不可恢复。正确做法是恢复：`UPDATE ReportSessions SET Status='finalizing', CommittedAt=NULL WHERE Id=? AND Status='committed'`，然后执行 `python3 -m apps.cli.db.commit_session --session-id <id> --no-claim-commit`。**每次只用 `--session-id` 恢复一个 session** —— 不要改用手动 dispatch StaleSessionCleanup：该 workflow 没有 session id 输入，勾选 `apply` 会恢复**所有**符合条件的过期 session，把你没检查过的那些一并重放。**`pending_residual_count` 不能告诉你的两件事。**（1）它不能证明写入从未落地：`_commit_session_bulk` 先在一个批次里 UPSERT 正式表，之后才在另一个批次里标记 `ApplyState='applied'`，两者之间失败就会留下「数据已应用、行仍为 `'pending'`」的状态。`'pending'` 的含义是**未确认**，这正是不能删除的原因 —— 但 drain 是一次**重放**，对已应用的行会用旧 payload 重新 UPSERT，覆盖 `SessionId`、`DateTimeVisited`、演员字段以及种子的 `MagnetUri`/`Size`/`FileCount`/`ResolutionType`。（2）它只统计 `ApplyState='pending'`，而 drain 重放的范围更大 —— `_pending_distinct_hrefs` 从**两张** pending 表里取 `ApplyState IN ('pending','applied')`，因此 `applied` 残留也会被重新 UPSERT，drain 输出里的 `pending_marked_applied` 对应的是这个更大的集合，而不是 `pending_residual_count`。**drain 前的每一项检查都必须与 drain 自身的范围一致。** 对于隔了一两个 run 以上的 session，drain 前先查 drain 将要触及的行里是否有已被更晚 session 接管的：`SELECT COUNT(*) FROM (SELECT Href FROM PendingMovieHistoryWrites WHERE SessionId=? AND ApplyState IN ('pending','applied') UNION SELECT Href FROM PendingTorrentHistoryWrites WHERE SessionId=? AND ApplyState IN ('pending','applied')) p JOIN MovieHistory m ON m.Href=p.Href WHERE m.SessionId<>?`（三个参数都填同一个 session id）。把范围收窄到单张表、或只查 `ApplyState='pending'`，都会返回假零值，直接把你送进那次会覆盖数据的 drain。不过正式表一侧只 JOIN `MovieHistory` **是**足够的：`TorrentHistory` 没有 `Href` 列 —— 它挂在 `MovieHistoryId … REFERENCES MovieHistory(Id)` 上 —— 而 drain 对它触及的每个 `Href`（含只有种子的）都会无条件写 `MovieHistory.SessionId`，因此更晚的 session 无法在不改动该列的情况下接管种子。非零意味着重放会把这些行回退到本 session 的旧 payload —— 只有在可接受的前提下才继续 drain（重爬即可恢复），否则改为直接重爬受影响的 `Href`。**不要**用「pending 的 `Href` 是否存在于 `MovieHistory`」来做分类：该表按 `Href` 全局去重，重爬的影片本来就在表里，这个检查会给出「全部已应用」的假阴性。 |

---

## 验证手册（dev 分支 — Phase 3，6 步）

在将 Phase 3 升级到 `main` 之前，在 `dev` 上执行每个调度路径各一次：

1. **正常路径** — 在 `dev` 上以默认设置分发 `Daily Ingestion Pipeline`。预期结果：
   - Spider 运行，每次 history 写入通过 `db_stage_history_write`（通过查询 `PendingMovieHistoryWrites WHERE SessionId=<sid>` 验证）。
   - `Mark sessions as committed` 步骤运行 `db_commit_session_history`；session 以 `Status='committed'`、`pending_residual_count=0` 结束。
   - 邮件主题**无** `PENDING-ALERT` 前缀；**Pending Mode Verification** 块列出的每项指标均为绿色。
2. **进行中失败** — 在 dev 工作流文件中，于 `Step 1 - Run Spider` 后注入 `exit 1`。重新分发。预期结果：
   - `cleanup-on-failure` 任务触发；rollback CLI 通过 `_rollback_pending_in_progress` 调度（在 JSON 摘要中显示为 `mode='rollback_pending'`）。
   - 验证行中 `pending_staged_count > 0` 且 `pending_residual_count = 0`。
   - 邮件正文显示 `final_status='failed'`，无严重告警。
3. **Finalizing 失败** — 在 dev 工作流文件中，对 `Mark sessions as committed` 步骤的 Python 进程运行中途注入 `kill -9`（或临时猴子补丁 `db_finish_commit_session` 使其抛异常）。重新分发。预期结果：
   - `cleanup-on-failure` 发现 session 处于 `Status='finalizing'`，调度 `db_resume_finalizing_session`，驱动其到 `committed`。
   - `rollback-log` 制品显示恢复过程（`mode='resume_commit'`）。其验证记录（`commit_attempts=2`）只写入 `cleanup-on-failure` runner 上的 `reports/D1/d1_drift.jsonl`；`email-notification` 不等待该 job，因此本次运行的邮件不会显示它。
4. **软告警不触发暂停** — 在本地检查（无需运行工作流）：`pytest tests/unit/test_email_notification_p0.py -k resume_commit_attempts`。预期结果：
   - `commit_attempts=2 > Phase3_max (1)` 产生一条 `soft` 告警（`[PENDING-ALERT]`）。
   - `has_critical` 为 false，因此**不**写入暂停标记（软告警仅标注主题）。
5. **强制严重告警（ADR-006 暂停路径）** — 在 `dev` 上临时猴子补丁 `_commit_one_movie` 写入错误的 `PerfectMatchIndicator`，确保 `JAVDB_PENDING_SHADOW_AUDIT=1`。重新分发。预期结果：
   - 邮件主题前缀 `[PENDING-PAUSE]`。
   - `.publish-config.yml` 通过邮件任务的 `Alert + pause on critical pending alert (ADR-006)` 步骤获得 `pipeline_paused_until` 块。
   - 立即重新分发：`setup` job 中的 `Pipeline pause gate (ADR-006)` 看到未来时间戳，emit `paused=true`，所有下游 job 跳过。workflow 显示绿色但 spider / uploader / pikpak 都未执行。
6. **手动恢复** — `git revert` 暂停提交（或手动删除 `# ADR-006 pause marker` 整块）并再次分发。预期结果：
   - `Pipeline pause gate (ADR-006)` 报告 `paused=false`；下游 job 正常执行。
   - 验证行干净；邮件无告警前缀。

如果以上六步中任何一步偏离预期结果，**不要**将 Phase 3 升级到 `main`。捕获失败运行的验证行 + rollback 日志并提交 issue。

> 遗留 audit 模式验证已退役；附录 A 仅保留历史上下文。

---

## 文件索引

- CLI：[`apps/cli/db/rollback.py`](../../../../apps/cli/db/rollback.py)、[`apps/cli/db/commit_session.py`](../../../../apps/cli/db/commit_session.py)、[`apps/cli/db/cleanup_stale_in_progress.py`](../../../../apps/cli/db/cleanup_stale_in_progress.py)
- 核心辅助函数：[`javdb/storage/db/__init__.py`](../../../../javdb/storage/db/__init__.py)、[`_db_history_write.py`](../../../../javdb/storage/db/_db_history_write.py)、[`_db_rollback.py`](../../../../javdb/storage/db/_db_rollback.py)、[`_db_reports.py`](../../../../javdb/storage/db/_db_reports.py)、[`_db_session.py`](../../../../javdb/storage/db/_db_session.py)
- Phase 3 脚本：[`apps/cli/db/pending_health.py`](../../../../apps/cli/db/pending_health.py)、[`apps/cli/db/pending_alert_decision.py`](../../../../apps/cli/db/pending_alert_decision.py)、[`apps/cli/db/pending_alert.py`](../../../../apps/cli/db/pending_alert.py) *（ADR-006 PR-D 替代了已退役的 `pending_mode_auto_fallback.py`）*
- 邮件集成：[`javdb/integrations/notify/email.py`](../../../../javdb/integrations/notify/email.py)（`_format_pending_verify_section`、`_evaluate_pending_alerts`、`_format_health_snapshot_section`）
- 工作流：[`.github/workflows/DailyIngestion.yml`](../../../../.github/workflows/DailyIngestion.yml)、[`.github/workflows/AdHocIngestion.yml`](../../../../.github/workflows/AdHocIngestion.yml)、[`.github/workflows/RollbackD1.yml`](../../../../.github/workflows/RollbackD1.yml)、[`.github/workflows/StaleSessionCleanup.yml`](../../../../.github/workflows/StaleSessionCleanup.yml)
- 迁移：[`javdb/migrations/d1/2026_05_04_add_rollback_columns_*.sql`](../../../../javdb/migrations/d1/)、[`javdb/migrations/d1/2026_05_09_add_pending_history_tables.sql`](../../../../javdb/migrations/d1/)
- 方案参考：`.cursor/plans/ingestion_perfect_rollback_2152bae2.plan.md`（历史文件，不在仓库中）

---

## Appendix A — 已退役遗留 audit 回退

> **状态** — 已由 [ADR-005](../../../design/_archive/ADR-005-Db-Py-Retirement/ADR-005-db-py-retirement-and-repo-pattern.md) PR-4/PR-5 于 2026-05-22 退役。`JAVDB_HISTORY_WRITE_MODE=audit` 会降级为 pending，audit replay path 已删除，`MovieHistoryAudit` / `TorrentHistoryAudit` 不再属于当前 schema。

### A.1 时间线

| 日期 | 事件 |
|---|---|
| 2026-05-04 | X3 audit 混合方案作为默认 rollback 策略登陆 `main`。 |
| 2026-05-09 | Phase 0 / 1 / 2 — `PendingMovie/TorrentHistoryWrites` schema + pending 模式写入路径在 `JAVDB_HISTORY_WRITE_MODE` 后交付。 |
| 2026-05-11 | Phase 3 — Daily / AdHoc / TestIngestion 默认切换为 `WriteMode='pending'`；audit 回退保留用于紧急分发。 |
| **2026-05-13** | **Phase 4 — 宣布 Audit 废弃。** `db_upsert_history` 发出 `DeprecationWarning`；`JAVDB_AUDIT_WRITES_DISABLED` 终止开关可用；`apps/cli/db/cleanup_stale_session_audits.py` 切换为只读；`apps/cli/db/audit_archive.py` 定时任务开始运行。 |
| **2026-05-16** | **ADR-006 落地。** PR-A 把 Python `_resolve_write_mode` 默认从 `'audit'` 翻转为 `'pending'`。PR-C 把 Daily / AdHoc 上 `workflow_dispatch` 输入选项中的 `audit` 移除。PR-D 把 audit 自动回退替换为告警-暂停门（脚本重命名，`.publish-config.yml` 键从 `pending_mode_disabled_until` 切换为 `pipeline_paused_until`）。30 天 bake 期开始。 |
| *bake + ~30 天* | **ADR-005 D10 sign-off。** 若 bake 指标稳定（audit session 计数 = 0、无孤儿 audit、暂停脚本触发 ≤ 1 次/月），ADR-005 PR-1 启动。 |
| *ADR-005 PR-5 之后* | **硬退役。** `_resolve_write_mode('audit')` 记录警告并降级为 `'pending'`；rollback CLI 的 audit 重放分支被移除；audit 表从新的 SQLite + D1 schema 中删除（`MovieHistoryAudit` / `TorrentHistoryAudit` 通过 migration `v14` drop）。 |

### A.2 "废弃"在实践中的含义

- `db_upsert_history()` 在废弃窗口期间每次调用时发出 `DeprecationWarning`（之后已随 audit 路径一起移除）——直接调用者必须迁移到 `save_parsed_movie_to_history`（在 `WriteMode='pending'` 下自动暂存；显式的 `audit` 请求现在会降级为 `pending`）。
- `JAVDB_AUDIT_WRITES_DISABLED=1` 环境变量（2026-05-13 新增于已退役的 `javdb/storage/db/db.py`）将每次 audit 行 INSERT 变为空操作，同时仍允许 `MovieHistory` / `TorrentHistory` UPSERT 落地。默认为 `0`，因为 audit 回退在废弃窗口期间仍需要 audit 行；一旦所有工作流验证仅运行 pending 模式后翻转为 `1`。
- `MovieHistoryAudit` / `TorrentHistoryAudit` 已被删除（migration `v14`），rollback 不再重放 audit 行：对 `WriteMode` 不是 `pending` 的遗留 session，`apps.cli.db.rollback --scope history` 会记录警告并跳过 history 范围（`mode='skipped'`，`reason='audit_retired'`）。
- 破坏性清理辅助工具 `apps/cli/db/cleanup_stale_session_audits.py` 现为严格只读——传入 `--apply` 会记录废弃警告并静默降级为干运行。

### A.3 Audit 归档定时任务（`AuditArchive.yml`，已退役）

每周一 UTC 04:00（新加坡时间 12:00）运行。默认模式为干运行；操作员在一周的干运行报告看起来合理后通过 `workflow_dispatch` 升级为 `apply=true`。

该定时任务清理所属 `ReportSessions` 行早于 `--older-than-days`（默认 30）且属于以下三个类别之一的 audit 行：

1. `committed_expired` — 所属 session 为 `Status='committed'`（`db_mark_session_committed` 中的内联清理因成功路径步骤期间的暂时性 D1 错误而未触发）。
2. `failed_expired` / `in_progress_expired` / `finalizing_expired` — 所属 session 处于非已提交状态但已超过归档窗口。过期 session 定时任务已有多次机会将其驱动到已解决状态，因此 audit 行可以被回收。
3. `orphan_session` — 所属 `ReportSessions.Id` 不再存在。这些是 2026-05-08 事件产生的典型"幻影"行；归档窗口保证没有合法的清理工作流仍在请求它们。

```bash
# 干运行每周制品：
python3 -m scripts.audit_archive  # --target both --older-than-days 30

# 以更短窗口手动应用（事故响应）：
python3 -m scripts.audit_archive --apply --older-than-days 7 --target sqlite
```

### A.4 遗留 audit 模式验证手册（保留用于回退）

在 2026-05-22 退役之前，操作员强制 `WriteMode='audit'` 运行时适用 Phase 3 之前的 5 步 audit 手册：

1. 将 rollback 接线推送到 `dev`。确认 `cleanup-on-failure`、`Mark sessions as committed` 和 `RollbackD1.yml` 存在。
2. 冒烟测试成功路径。以 `write_mode_override=audit` 分发 DailyIngestion / AdHocIngestion。确认 `Mark sessions as committed` 将 `Status` 翻转为 `committed`，且该 session 的 `MovieHistoryAudit` 行被清理。
3. 冒烟测试失败路径。在 `Step 1 - Run Spider` 后注入 `exit 1`。观察 `cleanup-on-failure` 运行，rollback 日志报告 `mode='audit_replay'`，且验证行发出 `pending_staged_count=0`。
4. 冒烟测试手动工作流。以 `dry_run=true` 和刚回滚的 session id 分发 `Rollback D1 Session`。确认计数为零。
5. 在升级前恢复注入的失败。

> 自 2026-05-22 退役起此手册不可运行——`audit` 请求会记录警告并降级为 `pending`。Pending 模式是唯一支持的路径。逐字节历史重建需要手动恢复退役前的备份；`apps/cli/db/sync_d1_to_sqlite.py` 做不到，因为它只会把当前 D1 数据库同步到本地 SQLite。
- 测试：[`tests/unit/test_rollback.py`](../../../../tests/unit/test_rollback.py)、[`tests/unit/test_rollback_pending_mode.py`](../../../../tests/unit/test_rollback_pending_mode.py)
