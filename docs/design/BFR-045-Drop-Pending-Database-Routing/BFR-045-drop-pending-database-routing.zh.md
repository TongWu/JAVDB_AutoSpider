# BFR-045：drop_pending 访问错误的逻辑数据库

**状态：** 复核中 — 候选修复已实现；等待独立复核与配对落地
**日期：** 2026-09-19
**最后更新：** 2026-09-22
**严重性：** Medium (P2)
**审计项：** B09
**影响位置：** [javdb/storage/sessions/commit.py:214](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/storage/sessions/commit.py#L214)
**跟踪 Issue：** [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291)
**英文版本：** [English](BFR-045-drop-pending-database-routing.md)

## 症状

在 reports 与 history 分离的数据库中，Python `drop_pending` 报出 `no such table: PendingMovieHistoryWrites` 并留下暂存行。全局测试 fixture 将逻辑数据库合并为一个文件，掩盖了该路由错误。

Web Worker 存在相反的完整性故障：它捕获权威 history batch 的缺表错误后仍继续更新 reports。因此，只有一个 Pending 表的非对称 schema 会令原子删除失败、pending history 仍保留，但 session 却被标记为 committed。

## 根因

Python `commit_session()` 先通过 reports 边界读取 `ReportSessions`，随后错误地重用 reports 路径删除 `PendingMovieHistoryWrites` 与 `PendingTorrentHistoryWrites`。这些表属于 history 边界。状态更新原本位于删除之后，但错误的删除路由使操作从未到达权威的暂存 history 行。

后续复核又发现 history 删除成功后的第二个非严格 dual 缺口。reports 状态 primitive 使用新的 `DualConnection`；当其 D1 `UPDATE` 失败时，连接只记录 drift，却仍返回 SQLite row count、提交 SQLite 镜像，并让 `commit_session()` 报告成功，而权威 reports D1 仍停留在 `in_progress` 或 `finalizing`。

同一个 SQLite 优先的 `DualCursor.rowcount` 也泄漏到了成功响应。当两个 Pending 镜像已经发生漂移时，`pending_dropped` 描述的是 SQLite 而非权威 D1，因此可能把仅存在于本地的行计入结果，也可能漏报从 D1 删除的行。

删除前的生命周期检查在读取上也存在相同的权威缺口。D1 读取失败时，`DualConnection.execute()` 会回退到 SQLite，因此权威端为 `failed` 的 session 可能被误认为镜像中的 `in_progress`；随后两个 Pending 表族都会被删除，直到较晚的 reports 条件更新才暴露该不一致。

最终复核发现普通 pending 提交的首个内部 reports `in_progress -> finalizing` 转换仍为非严格。被吞掉的 D1 写入失败可使 SQLite 提交为 `finalizing`；后续内部转换观察到权威 D1 仍为 `in_progress`，只提交 D1，外层幂等转换再针对已经 committed 的权威端返回成功。因此结果会错误地报告 `committed`，而 SQLite 镜像永久停留在 `finalizing`。

Worker 虽将删除路由到 `HISTORY_DB`，却把 `no such table` 当成无害的全新 schema 情况。在 commit 边界无法安全地区分该异常与权威 schema 不完整或不对称；忽略异常会使失败的 D1 batch 之后仍发生 reports 状态转换。

## 修复

对 `b1cda67023b6ba0b43bb1a0cf0077b0e2c41b4e9` 的外部评审（线程 `discussion_r4067535529`）推翻了“一次 `batch_execute()` 调用必定对应一个原子 D1 请求”的假设。`D1_BATCH_LIMIT=1` 时，访问端口会拆分两条删除：第一条已提交，第二条永久失败，reports 未转换但权威 history 已部分丢失。限定修复要求在 `DualConnection`、`D1Connection` 和 `D1AccessPort` 之间显式传递 `atomic=True`，无论通用批次上限如何，都将两条 history 删除放入同一个请求。普通批处理仍按配置分块；原子调用绝不降级为逐条 D1 执行。传输重试及其来源标记保持不变，因此丢失响应仍会在接受删除计数前拒绝继续。事务型 SQL 传输回归覆盖两个合法 reports 预状态、D1-only/严格及非严格 dual、第二条语句永久失败、修复后显式重试，以及批次上限 1 和 50。

对 `4630a60046752b16d2c90c3028addfbbb306f639` 的复核发现 history 删除响应仍有缺口：原子删除可能已提交但响应丢失，重试仅返回 `[0, 0]`，无法还原首次计数。此次限定修复要求在 reports 转换前拒绝任何带重试来源的权威 history 删除结果，回滚 SQLite history 事务，并将 reports 保持在合法预状态。后续显式调用可以执行 session 范围的无操作 D1 删除、收敛镜像，并仅报告该调用的真实计数。不得从 SQLite、删除前计数或当前行缺失推算丢失的数量。

history 删除回归使用生产 `D1Connection` / `D1AccessPort` 重试与真实 dual 事务，仅用事务式 SQL 权威端替代 HTTP。在两个合法预状态及 D1-only/严格/非严格 dual 中，source-valid RED 为 12 个重试场景失败、6 个禁用故障控制通过；门卫使全部 18 项通过。仅禁用门卫会恢复同样 12 项失败，逐字节恢复后全部 18 项再次通过。测试证明原子 `[2, 1] -> [0, 0]` 提交后丢响应、重试返回正数时仍拒绝、没有 reports 更新、镜像回滚、显式重放以真实零计数收敛、无关行保留，以及提交后的晚到行保护（包括强制重放）。禁用故障控制在镜像只有两行时报告权威端实际删除的三行。

不确定响应修复区分“D1 条件更新成功但响应丢失”与真实零行竞态。访问端口保留每个结果的重试来源信息；只有经过重试的零行结果才可触发直接 D1 回读。恢复要求 session 身份、pending 写入模式和精确目标状态均匹配，committed session 还必须具有有效的权威提交时间。仅允许在既有事务内将 SQLite 镜像对齐到经验证的 D1 状态及时间。读取失败、权威数据无效、其他状态以及没有重试来源的零行结果仍须报错。这取代了“任何零行响应都证明转换未生效”的旧假设。重试耗尽仍然 fail closed；本修复并非针对既有漂移的通用修复。

使用真实 `D1Connection` / `D1AccessPort` 重试循环的回归最初呈现 7 个丢响应场景失败、23 个控制场景通过。扩展后的 34 项套件覆盖三个合法转换 primitive、严格及非严格 dual、D1-only、真实竞态、无效权威数据、完整 commit 调用及重放时保留晚到 Pending 行。仅移除重试来源赋值即可重现 11 项失败与 23 项控制通过；逐字节恢复后重新获得修复。这些是本地修复验证，并非独立 exact-head PASS。

Python `commit_session()` 现在为 `drop_pending` 删除打开 `HISTORY_DB_PATH`，并保留先删 history、后转换 reports 状态的顺序。history 连接支持 `batch_execute` 时，两条删除通过 `atomic=True` 一同提交，使 D1 即使在 `D1_BATCH_LIMIT=1` 时也在一个原子的 history batch 中执行。在非严格 dual 模式中，该操作会比较 history `DualConnection` 在 batch 前后的 D1 失败计数；新增的权威 D1 失败会在 history 上下文内以 `RuntimeError` 抛出，回滚 SQLite 镜像并拒绝 reports 状态转换。重试可以安全处理先前不确定的 D1 请求可能已删除的行。

随后的 committed 转换现在也在自身 reports 事务内显式启用相同的 fail-closed 检查。新增的 reports D1 失败会在退出上下文前抛出，使 SQLite reports 更新回滚至原始 `in_progress` 或 `finalizing` 状态。history 删除按设计保持完成；重试会执行无操作的 session 范围删除，然后在两个后端成功提交 reports。其他非严格 dual 写入保持既有行为。

对于 dual 模式中普通有效响应的删除，`pending_dropped` 从 batch 每个结果的 D1 游标汇总，不读取面向 SQLite 的 `DualCursor.rowcount`；权威计数缺失或无效时 fail closed。在 D1-only 和 dual 模式中，无论返回计数是零还是正数，`response_retried` 都会使操作在 reports 转换前拒绝该结果。SQLite-only 行为不变。即使首次超时尝试实际上未提交，也会保守地 fail closed，因为响应无法以持久证据证明这一事实。

dual 模式的删除前检查现在直接读取 reports D1 的 `ReportSessions`，不再经过可回退 facade，并将权威行的身份、写入模式与状态同 SQLite 镜像比较。D1 读取错误、权威行缺失或畸形、权威生命周期边非法、镜像读取错误或镜像不一致，都会在打开 history 前 fail closed。SQLite-only 与 D1-only 读取保持既有行为。

普通 pending 提交使用的两个内部 reports 转换现在都要求权威写入。`in_progress -> finalizing` primitive 会记录 D1 失败计数，并在 reports 事务内拒绝新增失败或未经验证的非 1 权威受影响行；已有的 finalizing-to-committed 路径同样获得该要求。对首个 reports D1 转换的 source-valid 故障注入现在会抛出异常，并使两个镜像都保持 `in_progress`；禁用故障的控制组会在两个镜像上都提交。

Worker 现在对所有 `HISTORY_DB.batch()` 错误（包括缺表）实施 fail-closed：返回顶层 `{ "error": { "code": "commit.failed", "message": ... } }` envelope 的 HTTP 500，且不更新 reports。修正 schema 后，重试会原子删除两个 Pending 表族并提交 session。已 committed session 的请求会在任何删除或 reports 写入前返回 HTTP 200 与 `pending_dropped: 0`，因此丢失响应后的重试既不会删除晚到行，也不会改变原始 `CommittedAt`。

Python API 采用相同的顶层 `commit.failed` envelope，共享 OpenAPI artifact 声明该 HTTP 500 响应。现有前端错误提取已读取 `error.message`，无需增加 fallback。

聚焦回归覆盖拆分的 SQLite 数据库、两个 Pending 表族、无关 session、先删除后改状态的顺序、支持 D1 的原子 batch、权威 history/reports D1 错误 fail-closed、普通 pending 提交的首个内部 reports 转换、权威预状态读取失败与镜像不一致、权威行缺失或畸形、镜像漂移时的权威删除计数、两个合法 reports 源状态、Worker 非对称 schema、schema 修正后的重试，以及重复/丢失响应重放。跨仓契约测试断言 HTTP 500、`commit.failed` 与共享 envelope。已修复的 B09 production-profile 场景现在作为普通通过测试运行，不再保留严格预期失败标记。

## 副作用

成功请求与响应保持兼容。失败 envelope 被有意统一为前端兼容的顶层 shape。Worker 既有的 reports 更新失败响应仍为 `207 partial_failure`，因为那是 pending 删除已经成功后的另一类情况。MCP action 仍返回 `commit_session failed` 并记录审计失败事件。

本次原子批次修复的候选来源：

- CICD PR [#315](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/315) 已包含 main `e100d387b3c24b4a8f9c1c1e2ff2684cd404563f`。本次修复从精确 head `b1cda67023b6ba0b43bb1a0cf0077b0e2c41b4e9` 开始；持久化修复报告记录最终推送 head 及后续 main 整合情况。
- 外部线程 `discussion_r4067535529` 在该 head 上发现批次拆分缺陷。修复后的 head 仍需新的独立复核；本记录不声明 exact-head PASS。
- Web PR [#54](https://github.com/TongWu/JAVDB_AutoSpider_Web/pull/54) 保持在 `4513576a12d8843a1b3d2f3decc0ed3595899adf`。此次仅修改 Python 批次提交；无需变更 HTTP 响应、OpenAPI artifact 或 Worker 源码。
- Web 依赖 main 的生成契约检查仍失败，等待发布顺序处理。两个配对 PR 均未合并，Issue #291 仍打开。

等待独立复核和配对落地期间，BFR 已恢复到活动设计目录。修复报告记录最终推送 SHA；候选实现与本地测试不代表批准、合并或 Issue 关闭。

## 后续工作

- [x] 实施并验证 Python history 边界以及权威 history/reports D1 失败修复。
- [x] 实施并验证 Worker 缺表 fail-closed 与 schema 修正后的重试。
- [x] 使已 committed 的 Worker 请求保持幂等，不删除 pending，也不修改 `CommittedAt`。
- [x] 对齐 Python 与 Worker 的 `500 commit.failed` envelope 和共享 OpenAPI 契约。
- [x] 令 dual 模式普通有效响应的 pending 删除数来自权威 D1，并移除已修复 B09 的严格 xfail。
- [x] 在 reports 转换前拒绝带重试来源的 D1-only/dual history 删除计数；使用真实传输重试与因果消融验证镜像回滚、显式重放、普通计数及晚到行保护。
- [x] 以直接且同镜像一致的权威 reports 读取门控 dual 模式 pending 删除。
- [x] 使普通 pending 提交的两个内部 reports 转换在新增权威 D1 失败时 fail closed。
- [x] 仅凭经验证的权威目标恢复重试后的零行 reports 转换，并在镜像中保留 D1 原始 `CommittedAt`。
- [x] 恢复活动双语记录、当前分支来源与入站链接。
- [ ] 对修复后的精确 CICD head 与未变更的配对 Web head 进行独立复核。
- [ ] 解决配对发布顺序并重新验证 Web 依赖 main 的生成契约门禁。
- [ ] 由协调者完成配对落地、最终 BFR 归档和 Issue 关闭。

PR #315 和 #54 已存在。本次修复没有编辑其描述或复核线程；独立复核、merge 与关闭 Issue 仍由协调者负责。
