# BFR-054: 登录墙把所有无 cookie 代理软封

**Status**: Fixed
**Date**: 2026-11-24
**Severity**: High
**Affected**: `javdb/infra/request.py`, `javdb/spider/fetch/fetch_engine.py`
**Related**: [BFR-053](../BFR-053-Login-Storm-Unsent-Session-Cookie/BFR-053-login-storm-unsent-session-cookie.zh.md), [PR #355](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/355)

---

## 症状

- BackfillTorrentQuality 运行 45355907976（2026-11-24 08:25 UTC）在两分钟内软封了全部 12 个无 cookie 代理：`Soft-banned after 2 consecutive None returns`。
- 封禁经代理协调器同步到所有 runner，剩余约 72 小时。只有已登录的 worker Milan-ARM1 还能用。
- 回填仍靠 Milan 单独跑完。DailyIngestion 会只剩一个代理起步，所以用 `apps.cli.ops.proxy_unban --all` 手动清空了封禁。
- 这一段的影片需要登录。无 cookie 的详情页请求，直连拿到 75 字节的页面，绕过服务返回 226 字节的登录墙。

## 根因

`RequestHandler.get_page` 在三处把登录墙变成了 `None`：

- 直连路径：对 `/v/` 的小响应重试后放弃；
- 首次绕过尝试：小响应会进入后备流程；
- 后备流程末尾：记一条 "appears to be a login page" 后返回 `None`。

`FetchEngine` 把每个 `None` 都计入软封阈值（2 次）。请求层已经判断为“会话问题，不是代理的问题”，但返回 `None` 丢掉了这个结论。

全站挑战有同样的问题，靠 `last_site_challenge` 豁免；登录墙没有豁免。每个 worker 遇到两部需要登录的影片就会被封，封禁用的是协调器的通用兜底 TTL。

## 修复

登录墙是 JavDB 给出的应答，所以 `get_page` 现在把它原样返回，不再返回 `None`：

- **直连路径：** `is_login_page` 命中的 `/v/` 小响应直接返回。发了 cookie 时直连请求会带上它，所以两种情况下这道墙都有意义。
- **首次绕过尝试和后备流程末尾：** 只对无 cookie 的请求返回登录墙。绕过服务会丢掉 cookie，带 cookie 的请求拿到的墙说明不了会话状态（BFR-053），这种情况仍返回 `None`。
- **日志：** 小响应告警现在附上正文前 120 个字符，用来查清那个 75 字节页面是什么。

`FetchEngine.fetch` 遇到登录页本来就会抛 `LoginRequired`，任务交给已登录的 worker，不动软封计数。

## 副作用

- **顺序详情路径：** `fetch_detail_page_with_fallback` 对小登录墙的处理与完整登录页相同。它会尝试刷新登录（受 `can_attempt_login` 限制），而原来只当作一次失败的请求。
- **经绕过服务的无 cookie 索引请求：** 小登录墙现在会进入现有的索引登录处理，与直连路径一致。

## 后续工作

- [x] 确认 75 字节直连响应是什么。验证运行 45420291666（#355 合并后，100 部需要登录的影片）没有一条小响应告警，也没有走绕过服务。98 次无 cookie 请求全部直接转交给已登录的 worker，软封 0 次，登录 0 次。可见 `is_login_page` 已能识别这个 75 字节页面，检测器不需要修改。
- [ ] 决定维护页是否也应豁免软封。它同样返回 `None`，引擎会计数。
