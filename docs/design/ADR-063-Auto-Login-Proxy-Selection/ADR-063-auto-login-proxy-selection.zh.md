# ADR-063：自动选择登录代理

**Status:** Accepted
**Date:** 2026-11-24
**Author:** Ted
**Related Implementation Plans:** [IMP-ADR063-01](IMP-ADR063-01-worker-login-block-state.md)、[IMP-ADR063-02](IMP-ADR063-02-spider-auto-login-proxy.md)
**D1 Write Class:** diagnostic <!-- 只有 D9 告警时 send_email 本来就会写的 EmailNotificationHistory 一行；新增的登录状态全部放在 GlobalLoginState Durable Object 中 -->

## 目录

- [背景](#背景)
- [决定](#决定)
  - [考虑过的方案](#考虑过的方案)
  - [设计决定](#设计决定)（D1 至 D10）
- [范围](#范围)
- [目标、非目标、反目标](#目标非目标反目标)
- [后果](#后果)
- [上线步骤](#上线步骤)
- [留给实现者的事项](#留给实现者的事项)
- [实施路线](#实施路线)
- [参考](#参考)
- [状态记录](#状态记录)

## 背景

JavDB 每个账号只允许一个活动会话，Cloudflare 按 IP 挑战登录 POST。2026-11-24 对 13 个代理做了探测：12 个在登录 POST 上收到 `HTTP 403, cf-mitigated=challenge`，GET 仍然能通过，只有 Milan-ARM1 能登录。

[BFR-053](../BFR-053-Login-Storm-Unsent-Session-Cookie/BFR-053-login-storm-unsent-session-cookie.zh.md) 止住了造成这一局面的登录风暴：

- 继承的 cookie 现在会被发送。
- `LOGIN_PROXY_NAME` 改为硬绑定：只有指定的代理可以登录。
- GitHub 变量 `LOGIN_PROXY_NAME` 已设为 `Milan-ARM1`，2026-11-24 的回填运行确认了这一点。

硬绑定有效，但要靠人维护：

- 绑定的代理一旦被挑战，所有需要登录的页面都会失败，直到有人去改变量。
- 不实际探测就不知道哪个代理能通过，而每次探测本身就是一次登录 POST。

协调器（`JAVDB_AutoSpider_Proxycoordinator`，`src/global_login_state.ts`）已经具备自动选择所需的部分信息：

| 内容 | 现在在哪里 | 缺口 |
| --- | --- | --- |
| 当前会话所用代理 | `proxy_name` | `invalidate` 会清空它，cookie 一过期，最近一次可用的代理就被忘掉 |
| 每个代理的尝试结果 | `recent_attempts`（P2-C 缓冲） | 只有 `success`/`failure`，过了冷却窗口就被清理，没有失败原因 |
| 跨 runner 刹车 | P2-C 冷却（默认 3600 秒内 5 次失败） | 只有全局一档，不说明该避开哪个代理 |
| 登录租约 | `lease`，带 `target_proxy_name` | TTL 60 秒且不续期；一个租约只有一个目标；`publish` 必须与目标一致 |
| 告警 | `alert_dispatcher.ts`（`alert_history`、webhook） | 按告警 id 去重；只有 webhook，没有邮件 |

爬虫一侧，`login.py` 能识别两类失败：

- 登录页 GET 或登录 POST 上的 Cloudflare 挑战（消息里带 `cf-mitigated` 的值）；
- 验证码错误（HTTP 422）。

其余都算通用失败，密码错误（非验证码的 422）也在其中。登录 POST 被挑战后的 `cf_clearance` 重试在 `login_with_retry` 里，不在 `login_javdb` 里。失败信息只以消息字符串的形式传回协调器。

每次登录 POST 都有代价：失败会加重 Cloudflare 对该 IP 的惩罚，成功则会顶掉其他 runner 持有的会话。

## 决定

`LOGIN_PROXY_NAME` 留空时，爬虫自己选择登录代理：

1. 先试上次登录成功的代理。
2. 该代理的登录 POST 被 Cloudflare 挑战时，再试其他候选，每个进程最多 3 个不同的代理。
3. 被挑战的代理在 GlobalLoginState DO 里标记为“登录被拦”，为期 24 小时，期间所有 runner 都跳过它。
4. 代理池里所有代理都被拦时，需要登录的页面失败，每个被拦时段只发一封告警邮件。

设置了 `LOGIN_PROXY_NAME` 时，它仍是 BFR-053 规定的硬绑定。

### 考虑过的方案

记住的代理被挑战后，这一轮可以试 1 个、2 个或 N 个代理：

| 方案 | 行为 | 每个进程试几个代理 | 恢复时机 |
| --- | --- | --- | --- |
| A. 立即失败 | 需要登录的页面失败；标记该代理；下一轮换下一个候选 | 1 | 下一次运行（daily 最长要等一天） |
| B. 换一个 | 同一进程里只换一个候选再试 | ≤ 2 | 第二个候选能通过时，当轮恢复 |
| **C. 有上限地多试几个，每个代理有冷却期（已选）** | 最多试 N 个候选，跳过 24 小时内被拦过的代理 | ≤ N | 大多数情况下当轮恢复 |

一个被挑战的代理最多花 2 次登录 POST：第一次 POST，加一次 `cf_clearance` 重试。

选 C 的原因是：当轮恢复比少几次尝试更重要。它离 BFR-053 那种登录风暴很远，原因有三：

- 被拦标记跨 runner、跨运行共享，所以一个被挑战的代理每个 TTL 周期最多重试一次。
- N 按进程计数，不按运行时计数。
- 租约和 P2-C 冷却仍然生效（D8）。

### 设计决定

D1. **`LOGIN_PROXY_NAME` 改为手动覆盖。**
- 设置时：硬绑定，行为与 BFR-053 相同。绑定的代理仍会上报 `cf_challenge`（D4），所以在绑定期间，被拦名单和 `last_success_proxy` 也会逐步积累。被拦标记不会阻止绑定的代理登录。
- 留空时：自动选择（D5–D9）。这取代了现在留空时“任何代理都可以登录、轮询整个代理池”的行为。

D2. **DO 记住上次登录成功的代理。**
- 新增字段 `last_success_proxy`。
- 每次 `publish` 时写入。
- `invalidate` 不清除它。
- 在此改动之前写入的快照，默认取已存的 `proxy_name`。
- 由 `GET /login_state` 返回。

D3. **DO 维护登录被拦名单。**
- 新增字段 `login_blocked: { [proxy_name]: blocked_until_ms }`。
- `blocked_until = now + LOGIN_PROXY_BLOCK_TTL_SEC`。这是 `wrangler.toml [vars]` 里与 P2-C 参数并列的新变量，默认 `86400`。
- 读取时清理已过期的条目。
- 某个代理 `publish` 成功时，清除它的条目。
- `GET /login_state` 返回未过期的条目。

D4. **通过 `record_attempt` 上报被拦。**
- `POST /login_state/record_attempt` 接受新的可选字段 `reason: "cf_challenge"`。与 `outcome: "failure"` 同时出现时，写入被拦条目。
- 现有的自由文本字段 `detail` 保持不变。
- 不带 `reason` 时，该接口行为与现在相同，旧客户端不受影响。

D5. **失败分类及各自的后续动作。**
- `login_with_retry` 把最终的失败原因记在 `runtime.login.last_login_failure_reason` 上，因此不需要改任何函数的返回签名。

| 失败 | 是否标记被拦 | 自动模式下的下一步 |
| --- | --- | --- |
| `cf_clearance` 重试后，登录 POST 仍返回 `cf-mitigated=challenge` | 是（`cf_challenge`） | 立即换下一个候选；不再通过该代理发 POST |
| 登录页 GET 被挑战 | 否（常常是 bypass 主机坏了，见 BFR-053） | 本进程内不再用这个代理；换下一个候选 |
| 传输错误、代理不可达、固定页面校验失败 | 否 | 换下一个候选 |
| 验证码错误、其他 422（包括密码错误）、其他 403 | 否 | 留在同一个代理，受现有的每代理上限约束；不换代理，因为换了也解决不了 |

D6. **自动模式下的每次登录都按同一个候选顺序。**
- 顺序：
  1. `last_success_proxy`，前提是它在代理池里、没有被拦、对应 worker 可用。
  2. 其余未被拦的代理。配置了健康信号时，按 `proxy_selection_signal.score_for` 排序；否则保持代理池原有顺序。
- 覆盖 `LoginCoordinator` 里所有会登录的分支：
  - 代理池轮询；
  - `handle_login_required` 里触发登录的 worker 在自己代理上的登录；
  - 会话过期时的切换及其重试。
- 被拦检查放在 `_may_log_in` 里，所有分支都会遵守。
- 已封禁或已退出的 worker 仍按 BFR-053 排除。

D7. **预算按进程计。**
- 每个 Python 进程最多有 `LOGIN_PROXY_CANDIDATE_LIMIT = 3` 个不同的代理尝试登录。这是写死的常量，不是配置项。
- 这个计数器和每代理尝试计数器（`login_attempts_per_proxy`、`login_total_budget`）一起，从 `runtime.login` 移到模块级状态。回填每 50 部影片新建一个运行时，计数器挂在运行时上就会每批都被重置。
- `LOGIN_ATTEMPTS_PER_PROXY_LIMIT` 和 `LOGIN_MAX_RETRIES` 的含义不变。
- 一次运行起多个进程的 workflow，每个进程各有 3 个名额：
  - BackfillTorrentQuality 每批一个进程；
  - SubscriptionMonitor 每个演员一个进程。
  全局上限由 D3 保证。

D8. **每个候选一个租约。**
- 每个候选单独申请租约，`target_proxy_name` 设为该候选。租约 TTL 从 60 秒提高到 300 秒（Worker 允许的上限）。这取代了现在“整轮轮询共用一个 60 秒租约”的做法。
- 一次登录应当在租约内结束（尽力而为，见下）。`login_with_retry` 可能跑得比 300 秒更久（`LOGIN_MAX_RETRIES` 默认 8 次，每次验证码请求最长等 60 秒），所以协调器给它传一个截止时间：拿到租约后 240 秒。截止时间从发出租约请求前算起（响应慢也不会延长它）。过了截止时间，`login_with_retry` 不再开始新的尝试，`login_javdb` 也不再发登录 POST，这次登录以原因 `other` 失败。这样失败的登录不会拦代理，也不会发布。已经发出的请求不会被打断，POST 之后的固定页面验证也不受限，所以这只是尽力而为的上限：240 秒到 300 秒 TTL 之间的 60 秒是余量。
- 每次拿到租约后，协调器调用 `GET /login_state`：
  - 如果已经发布了更新的 cookie（version 高于本地），直接继承它并停止。此时再登录只会顶掉对方刚拿到的会话。
  - 如果该候选已经被拦，跳过它。
- 每个候选的 `record_attempt`（需要时带 `reason`）在 `release_lease` 之前发出，这样在被拦标记写入之前，其他 runner 不会去试同一个代理。
- 现在整轮轮询只记一条合并的失败、算在提示代理头上；改为每个候选各记一条。
- P2-C 冷却和 BFR-053 的规则保持不变：
  - 没有符合条件的代理时，不拿租约、不记录失败；
  - 已退出的 worker 永远不会被选中。

D9. **全部被拦时的告警。**

触发条件：
- 仅限自动模式。
- 有需要登录的页面在等待。
- `GET /login_state` 显示代理池里所有代理都被拦。

以下情况不触发：
- 预算用尽（D7）；
- DO 不可达（D10）；
- 硬绑定模式；
- dry run。

去重方式：
- 爬虫调用新增的 `POST /login_state/report_all_blocked`，带上代理列表。
- DO 在自己的快照里记下 `last_all_blocked_alert_until`：上一次告警所列代理里最晚的 `blocked_until`。`alert_history` 在 RunnerRegistry DO 里，它的 `/do/alerts` 路由对重复 id 也返回成功，无法判断这一行是否新写入。
- 只有这个时间已过（或从未设置）时，DO 才返回 `first: true`。它先存下新值，再通过现有的 `recordAndDispatch` 记录告警（id 为 `loginblk-{最早的 blocked_until}`），由它写入 `alert_history` 并推给 webhook。
- 所以窗口内某个代理被重新测试又被重新拦住，或者另一个 runner 报来不同的代理列表，都不会再发邮件。被拦的时间超过一个 TTL 才会再提醒，大约每个 TTL 一次。
- 所以所有进程和 runner 加起来，每个被拦时段只发一封邮件。

发送内容：
- `first` 为 true 时，爬虫通过 `javdb.integrations.notify.email.send_email` 发邮件。
- 邮件列出每个代理及其 `blocked_until`（UTC），并附运行链接。
- 采用延迟导入，因为导入邮件包时会设置日志。
- `send_email` 照常写一行 EmailNotificationHistory（见 D1 Write Class）。
- SMTP 失败时记日志并返回 `False`，运行继续。

workflow 改动：
- 运行爬虫但还没有 SMTP 配置的 workflow 补上映射：BackfillTorrentQuality、SubscriptionMonitor、TestIngestion。

D10. **协调器不可用时放行。**
- DO 连不上，或者 Worker 还是没有这些字段的旧版时，爬虫按“没有代理被拦、也不知道上次成功的代理”处理。
- D7 仍把每个进程限制在 3 个代理以内。

## 范围

**范围内：** `LoginCoordinator`，即 daily、ad-hoc、回填和订阅运行使用的并发登录路径。

**范围外：**
- 顺序执行的 `fallback.py` 路径。
- `apps.cli.login`。
- `ProxyLoginProbe`。
- API 的登录刷新 “pool” 模式（`system_service.py`）。它会轮询代理池里的每个代理，与下面的反目标冲突，列为后续工作。

## 目标、非目标、反目标

**目标**

- 不再需要人工维护登录代理。上线后可以清空 `LOGIN_PROXY_NAME`。
- 记住的代理被挑战、而另一个代理能通过时，当轮就能恢复。
- 被挑战的代理在所有 runner 之间，每个被拦 TTL 内最多再登录一次。
- 没有代理可用时，有人会收到一封邮件。

**非目标**

- 在运行之外主动探测被拦的代理。被拦标记到期后，下一次需要换代理的登录会自然复测它。
- 手动预置被拦名单。
- 提高验证码识别准确率。
- 被拦名单的仪表盘视图。运维可以通过 `GET /login_state` 查看。

**反目标**

- 任何一个进程通过代理池里的每个代理都发一遍登录 POST。
- 不同 runner 同时登录。
- 同一个被拦时段发出多封告警邮件。

## 后果

### 正面

- 正常运行时不再需要手动绑定。被拦的代理会在当轮被自动替换。
- 登录流量按进程（3 个代理）和按代理（所有 runner 合计每个 TTL 一次登录）都有上限。BFR-053 之前的上限是每个运行时 78 次。
- 回填每批重置预算的问题被修复（D7），关闭 BFR-053 的一项后续工作。
- 60 秒租约的空窗被消除（D8），关闭 BFR-053 的另一项后续工作。

### 负面

- 需要修改单独的 Worker 仓库并手动执行 `wrangler deploy`，还要更新 Python 客户端。Worker 要先部署；中间这段时间由 D10 兜底。
- 被误判拦截的代理要停用 24 小时。D5 只在 `cf_clearance` 重试后 POST 仍被挑战时才标记，以减少误判。
- 在新代理上每次登录成功，仍会顶掉其他 runner 的会话，因为账号只有一个会话。D8 的“先继承再登录”保证只在确实需要时才登录。
- 多个进程里的被挑战候选可能触发 P2-C 冷却（每小时 5 次失败），影响所有 runner。这是有意保留的全局刹车。

## 上线步骤

1. 部署 Worker（D2–D4、D9 的接口）。这些改动只增不改。
2. 合并爬虫改动，此时 `LOGIN_PROXY_NAME` 仍保持设置。硬绑定模式下的运行会记录 `last_success_proxy` 和被拦条目（D1）。
3. 清空 `LOGIN_PROXY_NAME`。第一次自动运行从 `last_success_proxy` 开始。

## 留给实现者的事项

以下留给实现计划：

- Worker：
  - 旧快照的字段默认值；
  - `LOGIN_PROXY_BLOCK_TTL_SEC`；
  - `report_all_blocked` 路由；
  - vitest 覆盖 publish、invalidate、带 `reason` 的 `record_attempt`、get、`report_all_blocked`。
- Python 客户端：
  - `LoginStateGetResult` 增加 `last_success_proxy` 和 `login_blocked`；
  - `record_attempt` 增加 `reason`；
  - 新增 `report_all_blocked` 方法。
- 协调器的 D5–D8 改动，以及邮件正文。
- 测试：
  - 候选顺序；
  - `cf_challenge` 会标记并跳过；
  - GET 被挑战时跳过但不标记；
  - 验证码错误时留在同一个代理；
  - 计数器在同一进程的多个运行时之间保持；
  - 每个候选一个租约，且先记录再释放；
  - 有更新的 cookie 时继承它，而不是登录；
  - 全部被拦时邮件只发一次，dry run 时从不发；
  - 对旧 Worker 放行。
- 文档：
  - `javdb-login.md` 和 `github-actions-setup.md`（`LOGIN_PROXY_NAME` 改为手动覆盖）；
  - `proxy-coordinator.md`（新的 DO 字段和路由）；
  - `config.py.example`；
  - CONTEXT.md 新增术语“登录被拦代理”；
  - 中英文同时更新。

## 实施路线

| 阶段 | IMP | 交付 | 推迟 |
| --- | --- | --- | --- |
| 阶段 1 | [IMP-ADR063-01](IMP-ADR063-01-worker-login-block-state.md) | Worker：D2–D4、`report_all_blocked`（只增不改，向后兼容）。租约 TTL 不需要改 Worker：Worker 本来就把上限卡在 300 秒，由爬虫（阶段 2）去申请 | — |
| 阶段 2 | [IMP-ADR063-02](IMP-ADR063-02-spider-auto-login-proxy.md) | 爬虫：D1、D5–D10、workflow、文档 | 范围外的登录路径、运行之外的主动探测 |

## 参考

- [BFR-053](../BFR-053-Login-Storm-Unsent-Session-Cookie/BFR-053-login-storm-unsent-session-cookie.zh.md)：登录风暴与硬绑定
- [BFR-001](../_archive/BFR-001-Login-Proxy-Mismatch/BFR-001-login-do-publish-proxy-mismatch.zh.md)：cookie 与签发它的代理绑定
- `JAVDB_AutoSpider_Proxycoordinator/src/global_login_state.ts`、`src/alert_dispatcher.ts`
- [Proxy Coordinator 手册](../../handbook/zh/self-hoster/proxy-coordinator.md)

## 状态记录

- 2026-11-24：提出
- 2026-11-25：已接受（负责人审阅了全部决定）
