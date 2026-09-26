# ADR-061：按使用方追踪配置来源并保留不可变脱敏任务快照

**状态：** Accepted — 已在 [#318](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/318) 与 [Web #55](https://github.com/TongWu/JAVDB_AutoSpider_Web/pull/55) 中实现；Operations D1 生产迁移待执行
**日期：** 2026-09-22
**跟踪 Issue：** [#300](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/300)
**D1 Write Class：** Diagnostic（ADR-042），同步确认，不将排队写入视为成功
**关联实施计划：** [IMP-ADR061-01](IMP-ADR061-01-config-snapshots.md)
**英文版本：** [English](ADR-061-consumer-config-job-snapshots.md)

## 背景

保存配置不能证明进程实际消费了什么。Python API 合并默认值、已导入的配置模块和稀疏覆盖存储，中央 CLI `cfg()` 则读取自己的模块和调用方默认值。Cloudflare 派发 GitHub Actions 时无法观察 runner。既有合并配置视图及 BFR-044 传播修复不提供历史使用方证据。

## 决策

任务启动时捕获独立、版本为 1 的脱敏使用方记录。Operations D1 是唯一权威存储，包括 SQLite 部署；缺少 D1 凭据时证据不可用。快照是诊断写入，不能改变任务成功、Pending 历史或 Session 回滚语义。记录以 `(job_id, consumer)` 为键，仅插入，数据库触发器拒绝 UPDATE。仅删除超过 90 天的记录，重试不刷新过期时间。job ID 标识一次启动而非 Session；独立 CLI 生成自己的 ID，API 仅通过环境传递该 ID。嵌套任务使用独立 ID。

使用方为 `api_process`、`cli_accessor`、`launched_job`。API 使用与运行时同一解析器，来源为 `default`、`config_module`、`override_store`、`derived`。中央访问器记录真实调用及调用方默认值，并立即脱敏；不同默认值的多个调用保留为独立观测。明确标注部分范围：直接导入及之后的读取不可观测。spider/pipeline 在启动导入及参数解析后分别记录访问器观测和启动参数。任务使用方仅证明观察到的启动参数；未接入的运行时、插件以及后续 coordinator 动态覆盖明确不可观测。父进程不得推断子进程消费了 API 值。Worker 记录请求时的 D1/默认配置视图，并覆盖实际派发使用的环境绑定解析结果，派发时 Python CLI 和远程 runner 明确不可观测。runner 启动钩子形成独立证据，不追认派发证据。

纯核心序列化器拥有脱敏责任，Worker 提供等价实现并共享 golden fixture。只保留经过审查的布尔、数值及经过验证的有限枚举值。所有凭据（含用户名、token、cookie、URL、代理字典、任意 JSON、自由字符串）和未知字段仅保留安全存在性及来源元数据；不保存后缀、长度、路径、原始异常、密钥摘要或可复用指纹。显式 sensitive 元数据和字段名检测优先于允许列表。该保守策略有意隐藏部分非敏感自由文本。来源、使用方及原因均为固定枚举，不能来自用户输入。拒绝非有限数值。SHA-256 只覆盖规范化脱敏 JSON（ASCII 键排序、紧凑表示、安全整数/布尔/字符串），不能证明密钥身份或相等。摘要包含时间戳和使用方，不包含摘要及持久化状态；捕获后的修改不会改变历史。

`GET /api/config/consumers` 返回 `{schema_version: 1, consumers: [...]}` 独立实时观测。`GET /api/config/job-snapshots/{job_id}` 返回 `{schema_version: 1, job_id, consumers: [...]}`，固定包含三个使用方。使用方含 `consumer`、`status`（`captured`、`observed`、`unobservable`、`snapshot_unavailable`）、`reason`、`snapshot`（对象或 null）、`digest`（字符串或 null）。实时视图只能为 `observed`，不能标为 `captured`。缺失或过期为 `snapshot_unavailable` / `no_retained_evidence`；不支持的使用方为 `unobservable`。查询本身过滤过期记录，不依赖清理完成。两个接口均限 admin，沿用认证和角色控制，不新增上传或写入 HTTP 接口。前端提供实时来源及 job ID 历史查询，明确显示未知和失败。

捕获、脱敏、持久化、诊断均隔离异常，不阻塞任务。仅 D1 确认插入（或读取相同已保存记录）后返回 `captured`。非预期捕获失败返回 `snapshot_unavailable`，输出固定脱敏 ERROR 告警及追加式本地诊断事件（不能当成权威快照）；GitHub Actions 另输出固定 workflow error annotation。`JAVDB_FORBID_DB_WRITES` 则是预期的零写入模式：返回 `snapshot_unavailable` / `writes_forbidden`，不构造 D1、不输出 ERROR/annotation，也不写诊断事件。告警不含异常内容或配置。Worker console 输出同样安全状态。清理由每日 Worker cron 和操作员 CLI 执行，保留固定 90 天下限。Operations D1 的保留删除在定时清理时执行，或仅在手动 apply 且所选范围为 `all` 或 `operations` 时执行；手动 `history` 和 `reports` 范围即使其自身的范围清理会 apply，快照仍只做 dry-run。部署前应用迁移；Python 捕获和清理遵守数据库禁写开关。本实施任务不授权生产迁移或部署。

## 诊断计数与 Python 派发身份澄清

诊断端口只观察已有的共享 Operations 熔断器，不创建 registry 条目，也不记录
传输结果。显式的逐端口 observe-only 模式原子地拒绝非 CLOSED 状态，绝不等待、
探测、重新启用、增加失败计数或因成功清零计数。普通端口保留既有触发与恢复行为。
这补足了此前仅 fail-fast 修复的缺口：限制获取等待本身并不能隔离诊断成功/失败计数。

Python 远程派发只解析一次不可变身份，保留现有优先级：`cfg('GIT_PASSWORD')`、
解析 `cfg('GIT_REPO_URL')`，仅当 URL 解析失败时回退环境变量 `GH_ACTIONS_REPO`。
同一身份同时提供给快照与 GitHub 客户端；API 已保存覆盖不是派发输入。远程
`api_process` 证据仅包含选中的 token 和仓库输入字段，脱敏为存在性/来源元数据
（包括默认/缺失值），绝不保留原始凭据或仓库字符串。本地 API 观测保留既有解析器
范围。不需要修改公开 schema、Worker 行为或迁移。

## 备选方案

1. **采用：逐使用方仅插入 D1。** 明确观测边界，隔离进程，保留历史且便于清理；需要启动钩子及跨后端测试。
2. **仅保存父进程合并配置。** 实现较小，但错误等同 API 与 worker 消费；拒绝。
3. **完整密钥指纹或原始配置。** 暴露凭据或可复用验证信息；禁止，加密原始快照也不符合要求。

## 影响

快照是部分运行证据，不能证明完整可复现或密钥相等。无 D1 时任务继续且证据明确不可用。版本及保守字段策略支持将来扩展，避免隐式采集字符串。不引入永久 SQLite 快照 schema 或镜像。直接导入及外部使用方明确不可观测。D1 清理不删除本地诊断日志，后者遵循常规日志保留策略。

## 验证

覆盖 API/模块/调用默认值/启动参数冲突、修改及重复捕获后的不可变历史、各敏感类别及嵌套凭据、密钥变化不改变摘要、来源枚举验证、D1 失败及禁写继续任务、90 天边界、admin 访问、Worker 一致性和前端不可用显示。SQLite 仅作为迁移 SQL 测试替身，不能成为生产权威。

## 状态记录

- 2026-09-19：预留未接受的审计提案。
- 2026-09-22：纳入 PO 已接受要求；创建 PR、合并、关闭 issue 前必须独立评审。
- 2026-09-26：[#318](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/318) 与 [Web #55](https://github.com/TongWu/JAVDB_AutoSpider_Web/pull/55) 的评审意见均已处理，两者同时合并。部署任一后端前，先将 `javdb/migrations/d1/2026_09_22_add_config_snapshots.sql` 应用到 Operations D1；生产迁移与部署仍由运维执行。

## 评审修订：启动覆盖与可信解码

Worker 的 GitHub 派发使用环境绑定中的 `GH_ACTIONS_TIER`、`GH_ACTIONS_TOKEN` 和 `GH_ACTIONS_REPO`，而不是可编辑的 D1 配置。共享解析器把完全相同的绑定解析结果提供给派发和观测；这些键覆盖冲突的 D1/默认值观测，即使未设置也标记为 `environment` 来源。三个字段均只保存元数据，仓库字符串和凭据不会进入快照。每次启动只解析一次，再把同一解析结果传给快照适配器与 GitHub 客户端。D1 值不能证明环境绑定的值。

完整启动清单：Python 通过 `POST /api/tasks/daily`、`/api/tasks/adhoc`、`/api/jobs/spider` 启动本地作业，通过 `/api/gh-actions/runs` 启动远程作业。Worker 的远程入口为 `/api/gh-actions/runs`、`/api/tasks/daily`、`/api/tasks/adhoc`、`/api/ops/qb/filter-small`、`/api/ops/rclone/run`、`/api/ops/cleanup/stale-sessions`、`/api/sessions/{session_id}/rollback`，以及 `/api/onboarding/test` 的 `qb` 和 `proxy` 组件。Python 的操作、回滚和初始化检测均为进程内同步执行，不启动作业；Worker 的 `javdb` 初始化检测为同步检查，`smtp` 不支持。读取、列表、取消接口不是启动入口。每次真实启动须在子进程启动或 GitHub 派发之前分配稳定的内部 `job_id` 并捕获快照。Python 的通用远程派发将三个使用方通过一个有界共享 Operations D1 批次捕获：每个使用方独立保留插入/读回结果，完成批次中的读回冲突只会使该使用方降级，而传输/批次失败会把每个尚未确认的候选使用方报告为不可用；连接始终关闭。远程派发将 CLI 和作业消费者持久化为不可观测。成功响应提供类型化的 `job_id` 和 `config_snapshot_status`；初始化保留现有 details 回执，同时增加类型化顶层回执。快照失败不阻塞作业，返回 `snapshot_unavailable` 并发出固定的脱敏告警，但上文的预期禁写模式除外。本地作业完成后的元数据保留该状态。

原因标识为有限枚举：`not_observed_in_this_process`、`capture_failed`、`writes_forbidden`、`observation_failed`、`no_retained_evidence`、`storage_unavailable`、`invalid_evidence`。已捕获/已观测记录必须具有空原因和通过校验的快照/摘要；不可观测记录只能使用 `not_observed_in_this_process`，内容与摘要为空；不可用记录使用其余原因，内容与摘要为空。尚未部署的迁移通过显式 SQL CHECK 约束持久化子集。解码器将存储视为不可信，验证完整脱敏表示和摘要，将无效记录替换为 `snapshot_unavailable` / `invalid_evidence`，不回显或记录原始文本；未知持久化使用方会被丢弃，绝不逃逸或重新归类成已知使用方。前端只显示已知原因标识，通过本地化的 polite 实时状态播报刷新/查询成功。

回归证据须覆盖每个启动入口、D1 与环境绑定冲突、含秘密金丝雀的异常存储记录、完成元数据、无障碍播报与因果负向验证。迁移部署和独立评审仍是独立关卡。

通用工作流输入可能包含任意凭据。为通用派发增加追踪不得引入第二份原始输入存储：输入只传给 GitHub 派发，新增通用作业记录的 inputs 置空。既有专用作业元数据不属于快照表示。

## 最终评审修订：诊断等待与相同重放

传输超时不能限制共享 D1 熔断器的获取等待：普通端口可能等完整个恢复窗口才尝试 HTTP。诊断快照连接必须在熔断器不是 CLOSED 时原子地立即失败，不探测、不等待、不改变其状态，也不绕过 D1 权威。普通存储客户端保持原有恢复行为。诊断 HTTP 尝试保留三秒传输超时且不重试；这并不是 DNS、配置解析或文件系统告警的统一墙钟时限。已经 OPEN 的熔断器为完整的捕获后启动路径增加零探测/等待时间，捕获返回 `snapshot_unavailable` 并发出脱敏告警，随后任务继续启动。历史快照读取在 FastAPI 工作线程池执行，避免同步 D1 I/O 阻塞事件循环。

插入确认可能只是冲突后的空操作，因此不能单独证明本次尝试已捕获。两端每次插入并读取确认时，都必须校验保留记录，并将其规范化脱敏内容及摘要与本次快照比较，包括时间戳和使用方。只有相同重放才返回 `captured`；时间戳、字段、来源、摘要或持久化状态不一致时，必须返回 `snapshot_unavailable`，内容和摘要为空。仓库层不匹配使用既有 `invalid_evidence` 原因；启动捕获保护层报告 `capture_failed` 并发出固定告警。失败捕获不得暴露旧内容、本次内容或异常文本。独立的已授权历史读取仍可返回原始有效证据。不可观测写入同样要求保留记录为不可观测、原因固定且内容/摘要为空。冲突不能覆盖记录或刷新过期时间。比较只涉及脱敏表示，不能证明密钥相等。

验证使用已 OPEN 的真实熔断器与虚拟时钟覆盖完整启动路径，使用事件门控的并发 FastAPI 请求，并用真实 SQL schema 进行两端相同/不同重放测试。因果消融须恢复有缺陷的等待、async 路由或未检查冲突，确认对应回归失败，再逐字节恢复并验证通过。

## 全量验证修订：隔离导入与仅 D1 模式

全量 CI 暴露了两项测试装置假设。认证启动测试重载或重新导入共享模块，替换了
FastAPI 已捕获的函数，并留下陈旧的父包绑定和进程密钥状态。这些测试必须在每个
用例结束后恢复原始模块命名空间、模块缓存条目、父包绑定和临时密钥状态，包括
启动失败的情况；生产认证和使用方权限测试保持不变。

旧迁移覆盖门禁假设每个 D1 表都属于本地初始化 DDL。ConfigSnapshots 明确不属于：
它是 Operations D1 中按任务标识的诊断证据，独立于 Session 回滚。检查**全部**迁移
列前，仅在一次性 SQL 测试数据库执行原始 D1 迁移，不豁免此表，也不添加本地生产
DDL。测试固定本地初始化不创建该表、复合标识、过期索引、UPDATE 拒绝，以及真实
Session 回滚前后 captured/unobservable 记录不变。既有迁移/仓库测试继续覆盖约束、
重放和保留期。SQLite 在此仅为 SQL 测试替身，不是采集回退或权威来源；生产存储
及配套 Worker 契约不变。

## 评审修订：CLI 证据归属与派发校验顺序

针对独立启动的首次修复让 CLI 启动钩子在每次启动时都把 `api_process` 写为
不可观测。这对 API 启动的子进程是错误的：父进程已为继承的 job ID 捕获
`api_process`，冲突后的读回会降级为 `invalid_evidence`，导致每次正常 API 启动
都发出虚假 ERROR 告警。

- 继承有效 job ID 的子进程只记录 `cli_accessor` 和 `launched_job`。`api_process`
  仅归父进程所有；因此父进程捕获失败时仍保持 `snapshot_unavailable`，不会被
  改标为不可观测。
- 独立启动生成 `cli-` ID，该 ID 不存在 API 进程。它将 `api_process` 持久化为
  `unobservable` / `not_observed_in_this_process`，历史查询不再把该使用方报告为
  `no_retained_evidence`。
- CLI 启动捕获与远程派发使用同一个有界共享批次：一次 Operations D1 请求，字段
  构建与读回结果相互独立，传输/批次失败时每个未确认的候选使用方均为不可用。
  spider/pipeline 开始工作前绝不逐个串行重试使用方。
- Python 通用远程派发在捕获前先校验 token 和仓库（构造客户端，无网络 I/O）。
  503 `gh_actions.config_missing` 响应不会返回 job ID，若先捕获，证据将无法关联却
  被保留 90 天。捕获仍在调用 GitHub 派发之前完成。

公开 schema、枚举、迁移和 Worker 行为均不变；Worker 已能为每个使用方解码不可观测记录。
