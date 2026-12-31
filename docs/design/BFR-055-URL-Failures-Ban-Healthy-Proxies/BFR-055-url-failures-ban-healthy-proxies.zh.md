# BFR-055: URL 自身的失败导致健康代理被全局封禁

**Status**: Fixed
**Date**: 2026-12-24
**Severity**: High
**Affected**: `javdb/spider/fetch/fetch_engine.py`, `javdb/spider/fetch/fallback.py`, `javdb/infra/request.py`, `javdb/spider/app/run_service.py`, `javdb/rust_core/src/proxy/pool.rs`
**Related**: [BFR-005](../_archive/BFR-005-Proxy-None-Not-Tracked/), [BFR-024](../BFR-024-CF-Managed-Challenge-Blind-Spot/BFR-024-cf-managed-challenge-blind-spot.zh.md), [BFR-025](../BFR-025-Site-Wide-Challenge-Bans-Pool-Via-Coordinator/BFR-025-site-wide-challenge-bans-pool-via-coordinator.zh.md), [BFR-054](../BFR-054-Login-Wall-Soft-Bans-Proxies/BFR-054-login-wall-soft-bans-proxies.zh.md), [ADR-043](../_archive/ADR-043-CF-Auto-Ban/ADR-043-cf-persistent-failure-auto-ban.zh.md)

---

## 症状

- 2026-12-24，一次通过 `FetchEngine.simple` 对 86 个列表 URL 的只读抓取，在约 7 分钟内失去了全部 14 个代理。
- 全部 28 行 `Process returned None` 都来自 9 个 `/video_codes/` URL。同一批代理上，演员、系列、片单和厂牌页面一直正常。
- 10 个代理被软封禁（`2 consecutive None returns`，协调器上剩余约 72 小时）。4 个被请求处理器封禁（`CF Bypass has failed 6 consecutive times`，剩余约 6 小时）。
- 这些封禁是误封：事后每个代理都一次就抓到了演员页面。

## 根因

**触发因素：这些 URL 不存在。** 当时的运行没有保存响应正文，所以在 2026-12-24 经 bypass 服务重新抓取了其中一个：`/video_codes/Q0GWK` 返回 JavDB 的「404，页面未找到」页，共 3228 个字符，与日志中的大小一致。以同样方式抓取的 `/video_codes/SNOS` 返回 40 部影片。其余八个失败的 URL 没有重新抓取，它们在日志中的表现相同。

- JavDB 自己的页面链接到 `/video_codes/<番号前缀>`，例如 `/video_codes/SIRO`。这次抓取用的是 `/video_codes/Q0GWK` 这类形似 ID 的 slug。
- 第十个 URL `/video_codes/yA` 在源列表里标注为前缀 ABF。它抓取成功，返回的 40 部影片全部以 `YA-` 开头，说明 slug 被当作前缀解析。
- 这个 404 能解释日志：直连请求因状态码抛出异常，只留下一行 debug 日志；随后 bypass 服务渲染出错误页，每个代理第一次是 3228 个字符，之后每次都是 1993 个（日志里写作 bytes）。1993 的那种页面没有抓到。
- 这个页面不是登录墙、质询页或维护页，所以没有检测器匹配它，也不应该匹配。现有证据不支持「需要登录」或「Cloudflare 规则更严」。

**设计缺陷：抓取失败在没有证据的情况下记到代理头上。** 有两处：

1. `_EngineWorker` 对每个 `None` 都计数。阈值 2 是有意的选择（BFR-005），但 `None` 无法区分坏代理和坏 URL。`task.failed_proxies` 已经表明同一 URL 在别处也失败，却没有代码读取它。
2. `RequestHandler._get_page_with_cf_bypass` 把任何小于 10,000 字节的页面当作 bypass 失败，即使 bypass 服务已经正常应答。每个页面加 2，三个页面就达到阈值 6。只有 bypass 成功才会清零，所以所谓「连续」失败跨越了成功的直连抓取。

第二处还会为每个页面向该代理的 Durable Object 发送一个 `cf` 事件；累计 6 个事件且没有成功时，它会自行封禁（ADR-043 D2）。

BFR-024、BFR-025 和 BFR-054 各自豁免了一种页面。下一种未识别的页面又打开了同一个漏洞。

## 修复

- **`fetch_engine.py`**：worker 记住自上次成功以来返回 `None` 的条目。只有当另一个代理抓到了该条目，它才计入软封禁。阈值仍为 2。这不需要知道页面是什么。
- **`fetch_engine.py`**：任务成功时，同时重置处理器的 bypass 失败计数。
- **`request.py`**：最后一次 bypass 尝试返回了可用页面时，正文偏小不再增加失败计数、不再发送 `cf` 事件，也不再抛出 `ProxyBannedError`。bypass 没有返回内容、返回错误，或返回 Cloudflare 封锁页（错误 1020，针对出口 IP）时，仍会计入。
- **`run_service.py`**：ad-hoc 运行如果一个索引页都读不到，现在以 `index_pages_unread` 失败（退出码 1）。有效的空页算作已读到。此前这类运行之所以失败，只是因为代理池被封。

2026-12-26 完成了两项后续工作：

- **404 是最终答案。** 直连返回 HTTP 404，或 bypass 服务渲染出 JavDB 的 404 页时，`RequestHandler.get_page` 立即停止并设置 `last_page_missing`。引擎把任务报告为 `page not found (404)`，不再尝试 bypass 或其他代理；评判先前在同一 URL 上失败的代理时，也不把它算作抓取成功；`fallback.py` 也立即返回。bypass 端口自身返回的 HTTP 404 不算，因为那里监听的可能是别的服务。对其他站点的请求（`validate_html=False`，即外部索引站）保留原有的重试。
- **顺序路径只切换代理。** `fallback.py` 原来用 `mark_failure_and_switch` 切换代理，日常索引页还会连续调用三次，所以一个读不到的页面就会封禁该代理，并把封禁通知到所有 runner。索引页和详情页现在都用新增的 `switch_proxy`，不计任何失败。遍历期间它会向 `get_page` 传入 `keep_proxy`：否则每次请求都会让代理池再前进一格，三个代理的池中会有一个始终轮不到。真正的封禁仍以 `ProxyBannedError` 的形式出现。

回归测试位于 `tests/unit/test_engine.py`、`tests/unit/test_request_handler.py`、`tests/unit/test_fallback_proxy_cascade.py`、`tests/unit/test_proxy_pool.py` 和 `tests/unit/test_index_run_guard.py`。

## 副作用

- **坏代理会稍晚被封**，要等它失败的 URL 中有两个在别处成功。
- **读不到但不是 404 的 URL 会在每个代理上都试一遍**，最终结果为 `all_proxies_failed`。代价是每个代理一次尝试，而不是整个代理池。
- **一次 404 即采信。** 如果 JavDB 曾对某个代理误报 404，该页面在本次运行中会直接失败，不再由其他代理复核。目前没有已知案例，但以前的运行只以 `DEBUG` 级别记录 404，所以日志无法排除这种情况。现在每个 404 都以 `INFO` 级别记录。
- **顺序路径不会因为单纯的失败封禁代理。** 每个页面的首次尝试仍会轮到下一个代理，所以失效的代理每次轮到时都会浪费一次尝试。
- **如果所有代理都不可用，不会有代理被软封禁。** 运行通过索引和详情守卫失败；由于每个任务都会遍历代理池，耗时更长。
- **单代理池永远不会被软封禁**，因为没有可对比的对象。
- 提交时没有 `entry_index` 的任务永远不计入软封禁。仓库内所有调用方都设置了它。

## 后续工作

- [x] 抓取一个失败的 URL，确认是 404（2026-12-24，见「根因」）。
- [x] 把直连 404 视为最终答案，让不存在的页面不再遍历代理池（2026-12-26）。ADR-067 已经让它不再在协调器的健康数据里记为 `failure`。
- [x] 让顺序路径（`fallback.py`）不再把失败的页面记到代理池头上（2026-12-26）。
