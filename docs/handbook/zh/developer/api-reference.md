# API 参考

本页列出 `apps/api` 暴露的 HTTP 端点。机器可读的权威 schema 位于 [`docs/api/openapi.json`](../../../api/openapi.json);前端仓库(`javdb-autospider-web`)生成的 TypeScript 类型即由其派生。

如需面向解析功能的 REST 用法(页面解析等),请参阅 [api-usage-guide.md](api-usage-guide.md)。

## Phase 1 前端控制台端点

这些端点于 2026-05 加入,用于支撑新的 Web 控制台(`javdb-autospider-web`)。

### 发现

- `GET /api/capabilities` — 运行时特性开关 + 版本信息。前端用它来按部署环境控制 UI 显隐。完整结构见 [openapi.json](../../../api/openapi.json)。

### 配置

- `GET /api/config` — 需认证的配置视图。所有敏感字段都会脱敏，包括凭据、token、密码哈希、签名密钥及代理中嵌入的凭据（`PROXY_HTTP`、`PROXY_HTTPS` 与 `PROXY_POOL`）。`include_secrets=false` 返回相同的脱敏结果。结构化值保持其 JSON 形状：`PROXY_POOL` 的条目会遮蔽代理 URL，`MEDIA_SERVERS` 仍是列表，其中每个 `token` 显示为 `********`，`base_url` 中的 userinfo 显示为 `********@`。
- `GET /api/config?include_secrets=true` — 仅 admin 可获取未脱敏配置；readonly 调用者会收到 `403`。
- `GET /api/config/meta` — 需认证的字段元数据，其中包括每个字段的 `sensitive` 与 `readonly` 标志。
- `PUT /api/config` — 仅 admin 可更新。对敏感字段提交脱敏占位符 `********` 会保留既有保存值，不会将其覆盖。提交的 `MEDIA_SERVERS` 列表中，值为 `********` 的 `token` 会保留相同 `instance` 服务器已保存的 token；被遮蔽的 `base_url` 仅在 URL 其余部分未改变时保留已保存的凭据。无法还原保存值，或两个服务器使用相同 `instance` 时，请求以 `422` 失败。

### Onboarding

- `GET /api/onboarding/status` — 返回 `{completed, required_missing[], skippable_missing[]}`。
- `POST /api/onboarding/test` — 测试某个组件(`javdb`/`qb`/`proxy`/`smtp`);返回 `{component, ok, message, details?}`。
- `POST /api/onboarding/complete` — 仅 admin;标记初始化完成。
- `POST /api/onboarding/dismiss-hint` — 仅 admin;关闭 Dashboard 提示卡片。

### 通用状态

- `GET /api/system/state?key=...` — 从 `system_state` 读取 KV 对。
- `PUT /api/system/state` — 仅 admin;写入 KV 对。

### 种子质量

- `GET /api/quality/evaluations?limit=&movie_href=` — 需认证、只读，列出 ADR-024 影子质量评估。省略 `movie_href` 时返回最近评估。
- `GET /api/quality/evidence/{info_hash}` — 需认证、只读，返回 `production_download` 角色的种子级证据。

以下三个端点由 ADR-024 IMP-08（assist 模式，2026-06-19）新增。仅当 `TORRENT_QUALITY_POLICY_MODE=assist` 时，底层评估行才会被带 gate 的 assist 评估器填充。

- `GET /api/quality/recommendations?movie_href=` — 需认证、只读。按分类返回当前生产选择与 `shadow_rank=1` 推荐候选，以及 reason-code 差异。响应结构：`{items: [{javdb_category, current, recommended, reason_diff}]}`。
- `GET /api/quality/needs-review?limit=` — 需认证、只读。返回 `decision='needs_review'` 或 `would_replace_current_choice=true` 的评估。`limit` 默认 50，上限 200；`limit<=0` → 400。
- `POST /api/quality/review-labels` — 仅 admin。请求体：`{info_hash, movie_href, scoring_version, label, note?}`，其中 `label ∈ accept | reject | skip`。通过 `TorrentQualityReviewRepo` 记录运维决策（该标注数据集供 Phase 3 调优阈值使用）。返回 `{status: "recorded"}`。`label` 非法 → 422。`reviewed_at` 由服务端生成；`reviewer` 从 JWT subject 读取。

### 用户意图与发现

这些端点是双后端接口：Python FastAPI surface 与 Cloudflare Worker mirror
暴露相同 shape。UI 渲染由 `capabilities.features.watch_intent` 和
`capabilities.features.subscriptions` gate。

- `GET /api/subscriptions?active_only=&limit=&offset=` — 需认证，列出已关注演员（`ActorSubscription`）。
- `PUT /api/subscriptions/{actor_href}` — 仅 admin；通过 `{actor_name?, active}` 关注或重新启用演员。存储键是规范化后的 `/actors/<id>` href。
- `GET /api/subscriptions/{actor_href}` — 需认证，读取单个已关注演员。
- `DELETE /api/subscriptions/{actor_href}` — 仅 admin；取消关注演员。
- `GET /api/new-works?actor_href=&include_dismissed=&limit=&offset=` — 需认证，列出已关注演员的新作 feed。
- `POST /api/new-works/{video_code}/dismiss` — 仅 admin；从默认 feed 隐藏某条新作。

### 会话(Sessions)

- `GET /api/sessions?state=&cursor=&limit=` — ReportSessions 的游标分页列表。
- `GET /api/sessions/{session_id}` — 会话完整详情,包含写入记录。
- `POST /api/sessions/{session_id}/rollback` — 仅 admin;请求体 `{dry_run, include_pending, restore_from_audit}`。
- `POST /api/sessions/{session_id}/commit` — 仅 admin;请求体 `{force, drop_pending, fanout_claims, emit_metrics}`。`fanout_claims` 与 `emit_metrics` 默认为 `true`,让 HTTP 路径与 CLI 的完整 commit 行为对齐(MovieClaim 协调器 fanout + `pending_session_verify` JSONL 写入);如需仅修改 DB,显式传 `false`。

### D1 迁移

仅 admin。仅 Python 后端提供 —— TypeScript Worker 未镜像该接口。

- `GET /api/migrations` — 列出 `javdb/migrations/d1/*.sql` 及其已应用状态,状态读自 `system_state` 中的 `migration_applied:<id>` 键。
- `POST /api/migrations/{id}/run` — 请求体 `{dry_run, acknowledge_unrecorded}`,默认分别为 `true` 与 `false`。
  - `dry_run=true` 返回 `{sql_preview, statements}`;`statements` 统计可执行语句数,不含注释。永远不需要 `acknowledge_unrecorded` —— 预览不改变任何东西。
  - `dry_run=false` 将迁移应用到 D1 并记录,返回 `applied: true`。对任何账本中没有标记的迁移(即所有并非由本端点应用过的迁移),还需要 `acknowledge_unrecorded: true` —— 见下方 `migrations.unrecorded`。

执行器从迁移文件自身的 `wrangler d1 execute javdb-<history|reports|operations>` 头部行解析目标数据库;当该行缺失或指向多个数据库时,**直接拒绝而非猜测**(`400 migrations.target_db_unresolved`)。

语句边界遵循 SQLite 的完整语句规则：`CREATE TRIGGER ... BEGIN ... END;` 定义（包括触发器体内的分号）会作为一个可执行 batch 条目，而不会被拆成多个不完整语句。

拒绝情形(均在任何语句执行前抛出)。其中仅依赖迁移文件本身的几项 —— `target_db_unresolved`、`empty`、`not_atomic`、`pragma_unsupported`、`drop_table_unsupported` —— 在 `unrecorded` **之前**判断,这样格式有问题的迁移会直接报出真正的错误,而不是把操作者训练成习惯性附带确认标志:

| 错误码 | 状态 | 含义 |
| --- | --- | --- |
| `migrations.backend_not_d1` | 409 | `STORAGE_BACKEND` 不是 `d1`/`dual`。 |
| `migrations.already_applied` | 409 | 已记录为应用过;重放不幂等的 `ALTER TABLE ADD COLUMN` 会中途失败。 |
| `migrations.unrecorded` | 409 | 该迁移没有标记 —— 这只说明「未经由本端点应用」,不等于「未被应用」。对照线上 schema 核验后,以 `acknowledge_unrecorded: true` 重发。 |
| `migrations.applied_state_unreadable` | 503 | 账本读取失败,「是否已应用」未知。fail closed —— 把「未知」当成「未应用」才是危险的那个猜测。 |
| `migrations.target_db_unresolved` | 400 | 没有唯一的 `wrangler d1 execute javdb-<db>` 头部。 |
| `migrations.unparseable` | 400 | 字符串字面量未闭合 —— 切分器无法判断语句在哪里结束,会送出半截语句。 |
| `migrations.empty` | 400 | 没有可执行语句。 |
| `migrations.not_atomic` | 400 | 语句数超出单个 D1 batch 的上限(50),只能分块执行 —— 即无法保证原子性。请改用 Wrangler。 |
| `migrations.pragma_unsupported` | 400 | 脚本包含 `PRAGMA`,而本执行器把所有语句打包进一个事务,事务内的 PRAGMA 是空操作。仓库中的实例是 `2026_05_13_session_id_to_text_reports.sql`。请改用 Wrangler。 |
| `migrations.drop_table_unsupported` | 400 | 脚本包含 `DROP TABLE`。批次内无法放宽外键,任何仍在引用该表的行都会让整批失败 —— 重建表的那几个迁移(`2026_05_13_session_id_to_text_*`、`2026_06_16_newworks_composite_pk`)即是实例。该拒绝是一刀切的,不去逐个分析引用关系。请改用 Wrangler。 |
| `migrations.claim_failed` | 503 | 无法在账本中预占该迁移,因而不能排除并发执行。任何语句都未执行。 |
| `migrations.connection_failed` | 503 | 无法打开 D1 客户端 —— 通常是凭据缺失。什么都没发出去,因此预占会被释放。 |
| `migrations.ledger_absent` | 409 | `system_state` 尚不存在,无法预占。此状态下只有创建该表的那个迁移可以执行;请先应用 `0042_system_state_table`。 |

所有语句作为**单个 D1 batch** 提交,该批次是原子的:要么整体落地,要么整体回滚。账本条目在执行**之前**以朴素 `INSERT` 预占 —— `system_state.key` 是主键,因此两个管理员并发执行同一迁移由 D1 串行化,而不是靠一个本进程无法保证原子的「先读后写」窗口;失败方会得到 `already_applied`。

另有三个在执行**开始之后**才产生的错误码,其中前两个的差别只在一点 —— D1 有没有告诉我们结果:

- `502 migrations.execution_failed` —— **确实什么都没落地**,这是被证实的而非假定的:要么根本没有请求离开本进程(熔断器在 POST 之前就拒绝了),要么恰好发出一次且被 D1 拒绝 —— 原子批次会整体回滚。预占会被释放,该迁移重新显示为未应用,修掉原因后可安全重试。若释放本身也失败,消息会明确说明 —— 重试前请先清除该标记。
- `502 migrations.outcome_unknown` —— 请求已经发出,但结果无法确定:超时、连接中断、未归类的异常、批次返回的结果数少于提交的语句数,**或者在传输层重发批次之后才收到的拒绝**。这些情形都**不是**回滚:D1 可能已经提交了该批次、只是响应在回程中丢失。最后一种尤其要注意 —— 传输层会自行重试瞬时失败,而迁移批次并不幂等,所以第一次尝试已提交、仅响应丢失时,第二次尝试会以 `duplicate column name` 之类被拒绝,那是在描述这次重试,而不是这个迁移。两个 502 的区分依据是端口的已发送请求计数,而不是异常类型。预占会被刻意**保留**,使该迁移显示为已应用,从而挡住误重放。请核对线上 schema:若变更已落地,保留该标记;若未落地,清除后重跑。
- `500 migrations.record_failed` —— 只有创建 `system_state` 自身的 bootstrap 迁移会走到这里:它没有可预占的账本,只能事后补记。schema 变更已经落地,**不要重跑**,请手工补记账本。

> **`applied` 的含义是「经由本端点应用过」,而非「D1 中已存在」。** `migration_applied:` 键只在这里被写入,因此用 `wrangler d1 execute` 执行的迁移(所有历史迁移都是如此)仍会显示为未应用。这正是 `acknowledge_unrecorded` **按迁移逐个**要求、而非只在账本为空时要求的原因:若以「账本为空」为条件,这道保护只覆盖一次请求 —— 第一次经 API 应用写入标记之后,其余所有 wrangler 应用过的文件都会失去这道减速带,却仍然显示为未应用。其中有几个是破坏性的 —— `2026_05_13_session_id_to_text_*` 这组会按硬编码列清单重建表并 `DROP` 原表,今天重放其中任何一个都会丢掉此后新增的全部列。没有记录即等于未知,而未知必须由人来回答,每个文件一次。

### 诊断 — 站点契约漂移(ADR-035)

站点契约漂移哨兵的只读接口。受 `capabilities.features.site_drift_sentinel` 控制(为 `false` 时前端隐藏漂移面板)。

- `GET /api/diag/ops-incidents?incident_type=site_drift` — 按类型过滤已持久化的运维事件;`incident_type=site_drift` 专门返回漂移事件(同时接受 `status`、`run_id`、`session_id`、`confidence`、`limit`)。
- `GET /api/diag/parse-field-health` — 每个契约字段最新一次已提交(committed)的解析健康度。响应:

  ```json
  { "items": [ { "page_type": "index", "field": "href", "severity": "critical",
                 "fill_rate": 0.99, "sample_count": 120, "observed_at": "...",
                 "baseline": null, "threshold": 0.99, "status": "ok" } ] }
  ```

  `status ∈ ok | critical_drift | soft_drift | no_baseline | insufficient_sample`。

### 测试模式(仅供 E2E)

- `POST /api/test/reset` — 仅当服务以 `TEST_MODE=1` 启动时存在。会清空 ops/history 表。**绝不可在生产环境启用。**
- `POST /api/test/seed-sessions` — 仅当服务以 `TEST_MODE=1` 启动时存在。幂等地写入三条确定性会话(`test-committed-001`、`test-finalizing-002`、`test-inprogress-003`),分别覆盖 committed/audit、finalizing/pending、in_progress/audit 三种生命周期,供真实数据 E2E rollback 测试使用。响应:`{seeded, session_ids}`。


## 使用方配置证据（ADR-061）

管理员可通过 `GET /api/config/consumers` 读取当前观测，通过
`GET /api/config/job-snapshots/{job_id}` 读取保留的任务启动证据。
两个接口均返回 `schema_version: 1` 和三个使用方：`api_process`、
`cli_accessor`、`launched_job`。历史响应还包含 `job_id`。
每项包含 `status`、`reason`、`snapshot`、`digest`。

- `observed`：当前未持久化的观测，不能证明历史任务配置。
- `captured`：Operations D1 已确认保存的不可变证据。
- `unobservable`：当前进程无法测量该使用方，例如 Cloudflare 派发端无法测量 GitHub runner。
- `snapshot_unavailable`：捕获或读取失败、禁止写入，或无保留证据；`snapshot` 和 `digest` 均为 null。

Python 本地 API 使用与运行时相同的解析器：覆盖存储 > 已导入配置模块 > 默认值，
旧式 qB URL 推导单独标注。Python GitHub 派发仅记录实际身份输入：token 来自
`cfg('GIT_PASSWORD')`，仓库来自解析 `cfg('GIT_REPO_URL')`，失败时回退环境变量
`GH_ACTIONS_REPO`。一次不可变解析同时提供给证据和客户端；已保存 API 覆盖不参与
该派发。这些字段仅包含存在性/来源元数据，绝不包含 token 或仓库字符串。
诊断读写只观察已有共享 Operations 熔断器，非 CLOSED 时立即失败，绝不创建、探测、
重新启用、触发或恢复熔断器，也不改变其计数；普通 D1 客户端保留正常恢复行为。
CLI 记录真实 `cfg()` 调用，包括不同调用方默认值，
不能从已保存 API 配置推断消费情况。由 API 启动的子进程会通过 `cfg()` 自行读取已保存的 override，
因此这些调用的来源为 `override_store`。任务证据限于解析后的启动选项；
直接导入、后续动态读取及外部使用方不可观测。`source` 为 `default`、
`config_module`、`override_store`、`derived`、`launch_options`、`environment`、`unknown` 之一。

仅经过审查的布尔、安全整数和有限枚举包含 `value`。密钥、URL、代理/JSON
结构、自由文本、小数和未知字段仅保留安全 `present`/`source` 元数据。
摘要为规范化脱敏 JSON 的 SHA-256，包含观测时间和使用方，不能证明密钥身份
或相等；比较任务时应比较字段观测。管理员可在设置 → 配置查看当前证据或按
任务 ID 查询历史。读取当前观测不会将其持久化。

### 迁移、保留与失败处理

部署任一后端前，通过既定 D1 迁移流程将
`javdb/migrations/d1/2026_09_22_add_config_snapshots.sql` 应用到 **Operations D1**。
配套 Web 仓库的 `server/contracts/config_snapshots.sql` 与其字节一致。
这是独立于 Session/Pending 历史的 `diagnostic` 写入；SQLite 永不作为生产
快照回退。运行时不自动建表。

记录以 `(job_id, consumer)` 为键，仅插入一次且拒绝 UPDATE。只有规范化脱敏
内容及摘要（含时间戳）相同的重复捕获才返回 `captured`；不一致时返回
`snapshot_unavailable`，内容/摘要为空并发出脱敏告警，历史查询仍保留原证据。
任何重放都不刷新过期时间。查询在精确 90 天边界隐藏记录。Worker 每日 03:17 UTC
清理，`StaleSessionCleanup.yml` 在定时执行或范围为 `all`/`operations` 的手动
apply 模式也清理；手动 `history`/`reports` 范围的快照清理保持 dry-run。操作员入口
默认 dry-run，保留期限固定：

```bash
python3 -m apps.cli.db.cleanup_config_snapshots
python3 -m apps.cli.db.cleanup_config_snapshots --apply
```

API 通过 `JAVDB_CONFIG_SNAPSHOT_JOB_ID` 将标识传给 spider/pipeline，子进程
读取后删除，避免后续嵌套任务继承。该子进程只记录 `cli_accessor` 和
`launched_job`，因为该 job ID 的 `api_process` 归 API 父进程所有。独立 CLI 生成
`cli-...` ID，输出 `CONFIG_SNAPSHOT_JOB_ID=...` 日志，并将 `api_process` 记录为
`unobservable`。CLI 启动捕获在一个有界 Operations D1 批次中写入其使用方。
Worker 派发证据属于派发任务 ID；远端 runner 拥有自己的 CLI ID，不能将父进程
证据误认为 runner 的消费证据。

D1 不可用或非预期捕获失败不会使任务失败，状态为 `snapshot_unavailable`，输出
固定脱敏 ERROR 告警及 GitHub Actions error annotation。Python 将脱敏诊断
事件追加到 `reports/D1/config_snapshot_events.jsonl`，该日志不是权威证据。
本地任务元数据还记录 API 捕获状态。快照告警不包含原始异常或配置载荷。
`JAVDB_FORBID_DB_WRITES` 是预期的零写入模式：在构造 D1 前返回
`snapshot_unavailable` / `writes_forbidden`，不输出 ERROR/annotation，也不写诊断文件。

### 启动回执与校验

Python 本地启动入口为 `POST /api/tasks/daily`、`/api/tasks/adhoc` 和 `/api/jobs/spider`；通用远程派发入口为 `POST /api/gh-actions/runs`。Worker 还通过 `/api/ops/qb/filter-small`、`/api/ops/rclone/run`、`/api/ops/cleanup/stale-sessions`、`/api/sessions/{session_id}/rollback` 和 `/api/onboarding/test`（`qb`/`proxy`）启动作业。Python 的操作、回滚和初始化探测为同步执行，因此没有远程回执。每次作业启动都先分配 `job_id` 并捕获快照，再开始工作；响应包含 `config_snapshot_status`（`captured` 或 `snapshot_unavailable`）。Worker 初始化也保留现有的嵌套 `details.job_id`。本地完成元数据保留原始捕获状态。

Worker 的 GitHub 派发和快照对 `GH_ACTIONS_TIER`、`GH_ACTIONS_TOKEN`、`GH_ACTIONS_REPO` 使用完全相同的环境解析器；这些字段来源为 `environment`，仅暴露存在性元数据。冲突的 D1 保存值或默认值不会覆盖环境绑定。Python 通用远程派发在一个有界共享 Operations D1 批次中执行三个独立使用方的插入/读回对，并始终关闭连接；某一使用方读回冲突只会使该使用方降级。它在捕获前先校验 GitHub token 和仓库，因此 `503 gh_actions.config_missing` 响应不会留下快照记录。远程 CLI 和 runner 记录明确持久化为不可观测，不声称观测到了 runner 的实际消费。

原因仅限 `not_observed_in_this_process`、`capture_failed`、`writes_forbidden`、`observation_failed`、`no_retained_evidence`、`storage_unavailable` 和 `invalid_evidence`。SQL 要求已捕获记录的原因为空，空载荷的不可观测记录使用固定原因。该迁移尚未发布，必须在部署前应用；`IF NOT EXISTS` 不会改造此前创建的开发表。可丢弃的本地开发数据库应使用该迁移重建测试表，不得删除生产证据。读取拒绝无效的状态/原因/载荷/摘要组合且不回显原始行文本，并会丢弃未知持久化使用方而非重新归类。前端拒绝未知原因文本，并通过本地化的 polite 实时状态播报刷新/查询成功。

通用工作流输入可能包含凭据；输入会传给 GitHub 派发，但不会复制到新增的通用作业追踪记录或配置证据中。

Python 诊断连接在共享 D1 熔断器不是 CLOSED 时立即失败，不等待或探测恢复；
普通存储客户端保留原有恢复行为。HTTP 尝试保持三秒传输超时且不重试
（并非 DNS/文件系统的统一墙钟时限）。历史快照读取和完整的本地启动处理函数
（`POST /api/tasks/daily`、`/api/tasks/adhoc` 和 `/api/jobs/spider`）在 FastAPI
工作线程池执行，避免同步捕获/启动 I/O 阻塞事件循环上的其他请求。
子进程或作业线程仍在捕获完成后才启动。
