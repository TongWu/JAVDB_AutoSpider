# BFR-053: 登录风暴——继承的会话 cookie 从未发送，随后每个代理都去登录

**Status**: Fixed
**Date**: 2026-11-24
**Severity**: Critical
**Affected**: `javdb/spider/fetch/fetch_engine.py`, `javdb/spider/fetch/login_coordinator.py`, `javdb/spider/fetch/session.py`
**Related**: [BFR-001](../_archive/BFR-001-Login-Proxy-Mismatch/BFR-001-login-do-publish-proxy-mismatch.zh.md), [BFR-024](../BFR-024-CF-Managed-Challenge-Blind-Spot/BFR-024-cf-managed-challenge-blind-spot.zh.md), [ADR-043](../_archive/ADR-043-CF-Auto-Ban/ADR-043-cf-persistent-failure-auto-ban.zh.md), BackfillTorrentQuality 运行 45112274206 / 45142832386 / 45155188913 / 45178292708，ProxyLoginProbe 运行 45323213819

---

## 症状

从 2026-11-23 起，BackfillTorrentQuality 运行卡住或失败：

- 运行 45178292708 一个批次都没完成。它大约每 50 秒记录一次 JavDB 登录失败，持续 40 分钟，最后报 `RuntimeError: FetchEngine: all proxies are banned`。
- 更早的几次运行在跑完几个批次后也以同样方式结束。
- 共享的封禁状态随后让当天的 DailyIngestion 也失败了。

运行日志显示一个有效会话被丢弃：

```
20:52:24  Engine startup: adopted cross-runtime login state from DO (proxy=Milan-ARM1, version=161)
20:52:24  Index login inherited: worker [Milan-ARM1] set as logged-in for login-required pages
20:53:12  [42/50][worker=USWest-OR-Node3] Login required, routing to logged-in worker [Milan-ARM1]
20:53:15  DO invalidated stale cookie (new version=162)
20:53:15  [45/50][worker=Milan-ARM1] Session stale, attempting re-login (stale: 1/3, logins: 0/6)
          LOGIN · attempt 1/78 · proxy Milan-ARM1
```

2026-11-24 对全部 13 个代理做了登录探测，结果如下：

- 12 个代理在登录 POST 上收到 `HTTP 403, cf-mitigated=challenge`。
- 只有 Milan-ARM1 登录成功。
- 登录页和验证码图片的 GET 在所有代理上仍返回 200，所以 Cloudflare 挑战的是登录 POST 本身。

## 根因

三个缺陷叠加成一个正反馈循环：每一次失败的登录都让下一次更容易被挑战。

**1. 从 GlobalLoginState DO 继承的 cookie 从未被发送。**

- daily 和回填的详情 worker 以 `use_cookie=False` 运行（`run_service.py:850`、`backfill_torrent_quality.py:115`）。`RequestHandler.get_page` 只有在 `use_cookie` 为真时才会附带 `_jdb_session`（`request.py:1198`）。
- `_inherit_login_state` 把继承的 cookie 写进已登录 worker 的 handler 配置（`fetch_engine.py:1750`），但没有任何代码读取它。
- 新登录之所以看起来能用，是巧合。固定页面校验（`session.py`，`use_cookie=True`）收到的 `Set-Cookie` 落进了 worker 的 curl_cffi cookie 罐，之后的请求带上了罐里的 cookie。
- 继承的 cookie 跳过了这次校验，所以第一个需要登录的页面就撞上了登录墙。
- 协调器随即把这个有效会话当成过期：在 DO 中将其作废（`login_coordinator.py`，`_invalidate_do_state_if_owned`），然后重新登录。
- JavDB 每个账号只允许一个活动会话，所以每次重新登录还会顶掉其他 runner 的会话。

**2. `LOGIN_PROXY_NAME` 只是偏好。**

- 首选代理用完登录次数后，或者过期会话触发切换时，`_find_and_login_next_worker` 会把池中其他所有代理都轮一遍。
- 登录预算为 `活跃代理数 × LOGIN_ATTEMPTS_PER_PROXY_LIMIT`，即每个运行时 78 次。
- 回填工具每 50 部影片就新建一个运行时，所以一次运行中预算会被重置很多次。
- 反复提交的登录 POST 把 Cloudflare 的惩罚扩散到了每个代理 IP。

**3. `attempt_login_refresh` 写死了 `max_retries=10`**，忽略了 `login_with_retry` 本来就会读取的 `LOGIN_MAX_RETRIES` 配置（默认 8）。

## 修复

- **发送 cookie（`fetch_engine.py`）：**
  - 当 worker 是协调器的 `logged_in_worker_id` 时，`_EngineWorker._fetch_html` 一律发送会话 cookie，不受 backend 的 `use_cookie` 影响。
  - 这与顺序路径一致：顺序路径在登录刷新后本来就强制 `use_cookie=True`（`fallback.py`）。
  - 其他 worker 不变，所以 cookie 仍只经它绑定的那个代理发出（BFR-001）。
- **硬绑定（`login_coordinator.py`）：**
  - 新增 `LoginCoordinator._may_log_in(worker)`。设置了 `LOGIN_PROXY_NAME` 时，只有该代理可以登录。
  - 轮询代理池时跳过其他所有代理。
  - 非绑定的 worker 永远不会在自己的代理上登录。如果它是已登录 worker 且会话过期，会直接切到绑定的代理。
  - 绑定代理用完次数、被封或不在池中时，需要登录的任务在本次运行中以 `login_exhausted` 失败。
  - 已启动又退出的 worker（例如达到单 worker 任务上限）不会被选来登录，不会收到委派的登录任务，也不会被当作登录队列的负责者。
  - 代理池轮询时如果没有符合条件的代理，会立即返回：不拿 DO 租约，也不记录失败，因此不会把所有 runner 推进 P2-C 冷却。
- **bypass 登录墙（`fetch_engine.py`）：** bypass 服务不会发送 cookie。它给已登录 worker 返回登录页时，不再算作会话过期：该 worker 改走直连（直连会带 cookie），或者让这次抓取失败。
- **重试配置（`session.py`）：** `attempt_login_refresh` 去掉了写死的 `max_retries=10`，改为生效 `LOGIN_MAX_RETRIES`。
- **测试：**
  - `tests/unit/test_engine.py::TestLoggedInWorkerSendsCookie`
  - `tests/unit/test_login_coordinator_park.py::TestLoginProxyPin`
  - `tests/unit/test_engine.py::TestBypassLoginWallForLoggedInWorker`
  - 依赖修复的用例在修复前的代码上都会失败。
- **文档：** `docs/handbook/{en,zh}/self-hoster/javdb-login.md`、`github-actions-setup.md` 和 `config.py.example` 中，`LOGIN_PROXY_NAME` 已改为硬绑定说明。

## 副作用

- 设置了 `LOGIN_PROXY_NAME` 后，如果绑定代理不可用，这次运行就抓不到需要登录的页面；以前会换别的代理去登录。这是有意的取舍：一次失败的运行，代价小于所有 IP 都被 Cloudflare 惩罚。
- `LOGIN_PROXY_NAME` 留空时，登录行为除重试次数外不变（10 → `LOGIN_MAX_RETRIES`，默认 8）。
- 已登录 worker 现在每个页面都发送 cookie，包括不需要登录的页面。这与临时（ad-hoc）运行（`use_cookie=True`）一贯的行为相同。

## 后续工作

- [x] 设置 GitHub 变量 `LOGIN_PROXY_NAME=Milan-ARM1`。它是 2026-11-24 唯一登录 POST 仍能通过的代理。
- [x] 在全部 13 台代理主机上把 CloudflareBypassForScraping 钉到同一个已知可用的版本。2026-11-24 有五台主机的 `/html` 返回 500 "Failed to bypass Cloudflare protection"：USEast-VA-Node2、Node3、Node5、France 和 Poland。
  - **原因：** 不是版本问题。原地重启过的容器残留了旧的 X 显示器锁文件，导致 Xvfb 起不来，浏览器报 `Missing X server or $DISPLAY`。
  - **修复：** 12 台 x86 主机已钉到 digest `sha256:0e679c1c…`（早于 v3.0，就是健康主机原本跑的镜像），并在启动前清掉锁文件。Milan-ARM1 保留它自己健康的 arm64 构建，浏览器同样是 Chrome 146。
- [x] 让 curl_cffi 的伪装目标（`chrome131`，`request.py:158`）与 bypass 服务报告的浏览器一致。`/cookies` 的 clearance 重试会换上那个浏览器的 User-Agent，但 TLS 指纹和 `Sec-Ch-Ua` 头仍是 chrome131。已在 [PR #354](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/354) 中改为 Windows 上的 Chrome 146。
- [ ] 对被挑战的 12 个代理逐个复测，每天最多一次。不要做全量 ProxyLoginProbe 扫描：每次登录成功都会顶掉共享会话。
- [x] 回填每个批次都新建运行时，所以登录计数每批都会重置。已修复：每个代理的尝试次数、总尝试次数和已尝试的代理集合现在放在进程级账本里，所有运行时共用（`login_total_budget` 本身仍按运行时判断）。见 [ADR-063](../ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.zh.md) D7 中规划。
- [ ] 运行中途由登录状态轮询器继承的 cookie，仍可能被一个在途的直连请求作废：该请求发出时没带 cookie，返回了登录墙。修法是给每个请求记下发出时的会话版本，版本不一致时跳过 DO 作废。这个窄窗口由 CodeRabbit 在 PR #353 合并后指出；启动时的继承不受影响。
- [ ] DO 登录租约 TTL 为 60 秒且不续期，而一次带重试的登录可能更久，其他 runner 可能因此同时登录。已在 [ADR-063](../ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.zh.md) D8 中规划。
- [ ] CI 运行中 `secrets.JAVDB_SESSION_COOKIE` 为空，所以每次运行都依赖 DO 里的 cookie。需要决定是否在那里保留一个种子 cookie。
- [x] 当时的修复假定 cookie 绑定在登录它的代理上（BFR-001），所以只让该代理发送。2026-12-24 的探测（[PR #366](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/366)）用同一个会话在全部 14 个代理上都拿到了已登录页面，因此新增 `SHARE_LOGIN_SESSION`（默认开启），让所有详情页 worker 在直连请求中发送它。仍然只有登录代理会登录。
- [x] 绕过服务登录墙的修复当时只覆盖了 `WorkerContext.fetch`。详情页走的是 `FetchEngine.simple`，它仍把这种登录墙当作会话失效并重新登录。现在两条路径规则一致。
