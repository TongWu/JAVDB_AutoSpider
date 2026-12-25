# ADR-065：由 Coordinator 管理代理名册

**Status:** Completed
**Date:** 2026-12-24
**Author:** Ted
**Related Implementation Plans:** [IMP-ADR065-01](IMP-ADR065-01-worker-proxy-roster.md)（Phase 1，Worker）、[IMP-ADR065-02](IMP-ADR065-02-cicd-pool-fetch.md)（Phase 2，CICD）
**D1 Write Class:** n/a <!-- 名册存放在 Durable Object 中，不写 D1 -->

## 背景

所有用到代理的 GitHub Actions workflow 都通过 `PROXY_POOL_JSON` secret 拿到整个代理池。
新增一个代理要编辑一整段 JSON，而 GitHub 不会再显示 secret 的内容，所以编辑者必须自己另存一份。

Proxy Coordinator 目前并不持有代理池：

- 代理是被动的。coordinator 不会联系代理，代理也不会联系 coordinator，流量由 runner 发出。
- coordinator 所知的"见过的"代理（`proxies_seen`）只是一份名字列表，由 runner 注册时从 secret 上报。
- [ADR-004](../ADR-004-Proxy-Discovery/ADR-004-proxy-discovery-via-runner-pool-upload.zh.md)
  有意不让 URL 和凭据进入 coordinator。

**目标：** 只在一个地方增删改代理，可以在 dashboard 操作，也可以由部署新代理的脚本完成。下一次 run 自动生效。

## 决定

由 coordinator 保存代理名册，并作为 GitHub Actions 的代理池来源。dashboard 与脚本使用同一套 HTTP API。
代理服务器上不安装任何东西。

本 ADR 取代 ADR-004 中"绝不上传 URL 或凭据"的规定。ADR-004 的其余部分（`proxies_seen` 与 runner 上报）保留。

### 考虑过的方案

| 方案 | 取舍 | 结果 |
|---|---|---|
| 名册 API，供 dashboard GUI 和部署脚本共用 | coordinator 从此持有代理凭据 | 负责人**选定**；代理 IP 固定 |
| 每台代理运行 agent 或 cron 上报地址 | 只有 IP 会变时才有用；每台服务器多一个要维护的东西 | 否决 |
| 保留 secret，用脚本通过 GitHub API 更新 | 不改 Worker，但 secret 读不回来，新增一条仍需在别处保存完整副本 | 否决 |

### 设计决定

**Coordinator（Worker）**

D1. **存储。** 在现有 `RunnerRegistry` Durable Object 中新增 `proxy_pool` 表，与 `proxies_seen` 并列。
不新增 Durable Object 类，也不需要 Wrangler migration。字段：名字（主键）、加密后的 URL、顺序、创建与更新时间。

D2. **API。** 只有一个路径 `/proxy_pool`：

| 调用 | 作用 | 主 token | Dashboard cookie | 注册 token |
|---|---|---|---|---|
| `GET /proxy_pool` | 按池顺序列出 | 完整 URL | 凭据和主机脱敏 | 拒绝 |
| `POST /proxy_pool` | 新增或修改一个代理 | 可以 | 可以 | 只能新增（D4） |
| `DELETE /proxy_pool?name=` | 删除一个代理 | 可以 | 可以 | 拒绝 |

`POST` 请求体：`{ "name", "http", "https"?, "position"? }`。

- 只有 `https` 与 `http` 不同时才单独存储，否则读取时由 `http` 推导，因此只改 `http` 时两者一起变。未给出 `position` 时，新代理排在池末尾。
- 名字已存在时，省略的字段保持原值，因此 GUI 编辑代理时无需显示 URL。`https` 传空字符串则恢复默认。
- `GET` 返回 `{name, http, https}` 对象，与 `PROXY_POOL` 现有格式一致，并附带 `position`。

D3. **校验。** 名字去掉首尾空格后为 1 到 256 个字符，不含逗号和控制字符（`proxy_ids` 以逗号分隔）。
URL 必须能解析，协议为 `http`、`https` 或 `socks5`，并带主机和端口。名册最多 32 个代理，
因为 `/recommend_proxy` 会忽略第 32 个之后的名字。错误信息绝不回显 URL。

D4. **注册 token。** 新增可选的 Worker secret `PROXY_REGISTER_TOKEN`，供部署脚本使用，只能调用
`POST /proxy_pool`：

- 名字不存在：新增，返回 `201`；
- 名字相同且内容完全一致：返回 `200`，脚本可以放心重跑；
- 名字相同但 URL 不同：返回 `409`。修改代理需要用 dashboard 或主 token；
- 请求体带 `position`：返回 `403`。第一个代理有特殊用途（`single` 模式、登录 CLI 的默认代理），
  所以该 token 只能追加到末尾。

因此注册 token 泄露后，既不能读取凭据，也不能改写已有代理。未设置该 secret 时，只有这条 token 通道不可用。
主 token `PROXY_COORDINATOR_TOKEN` 不得放到代理服务器上。

D5. **加密。** URL 用 AES-GCM 加密存储，方法与登录 cookie 相同，但使用单独的 secret
`PROXY_POOL_ENCRYPTION_KEY`。轮换 `PROXY_COORDINATOR_TOKEN` 不得毁掉名册。密钥缺失或任一条目无法解密时，
主 token 的 `GET` 返回 `503`，绝不返回残缺的池，也绝不存明文。dashboard 仍会列出受影响的名字，
以便重新填写或删除。

D6. **Dashboard GUI。** "Proxy roster" 面板列出名字、脱敏地址、顺序和更新时间，提供 **Add**、**Edit**、
**Delete**。编辑时 URL 输入框留空，并注明留空表示保持原值。删除需要确认。名字经过现有的 HTML 转义。

```
Proxy roster                                              [ + Add ]
#  Name            Address                 Updated
1  Tokyo-ARM1      http://***:***@***:7890  2026-12-24  [Edit] [Delete]
2  Milan-ARM1      http://***:***@***:7890  2026-12-24  [Edit] [Delete]
```

D7. **健康面板。** 新增代理时同时把名字写入 `proxies_seen`，删除时一并移除，现有面板无需等待一次 run
就能跟上名册。删除之前已启动的 run，或使用自己代理池的 run，注册时可能把名字重新加回来，
可用现有的 `DELETE /proxies_seen` 移除。封禁和限速记录按名字保存：删除后以同名重新添加会沿用，改名则重新开始。

**GitHub Actions（CICD）**

D8. **在生成 `config.py` 时拉取**，而不是等 spider 连接时。登录、探测等步骤会在 spider 之外读取
`PROXY_POOL`。代理池在一次 run 内固定不变，名册改动从下一次 run 生效。生成器继续只依赖标准库。

D9. **优先级。** `PROXY_POOL_JSON` 非空时以它为准，否则拉取名册。删除 secret 即切换，恢复 secret 即回退。
显式的 `[]` 表示"没有代理"，不会拉取。
未配置 coordinator URL 时同样不拉取，空代理池的行为与现在相同，没有 coordinator 的自托管用户不受影响。
日志会写明使用了哪个来源以及代理数量。

D10. **按 workflow 显式启用。** 只有带 `--proxy-pool required` 或 `--proxy-pool optional` 调用时，生成器才会拉取：

| 模式 | 拉取失败或名册为空时 | Workflow |
|---|---|---|
| `required` | job 失败 | DailyIngestion、AdHocIngestion、TestIngestion、SubscriptionMonitor、BackfillTorrentQuality、Migration、IndexProbe、SiteContractSentinel、CFBypassProbe、ProxyLoginProbe、ProxyUnban |
| `optional` | 警告并以空代理池继续 | QBFileFilter、RollbackD1、StaleSessionCleanup |

`required` 可以防止 run 悄悄用 runner 自己的 IP 访问 JavDB。回滚不能依赖 coordinator。
不使用代理池的 workflow 以及兜底通知配置不传该参数。拉取会尝试 3 次，超时较短，并且只通过 HTTPS
（或访问 localhost）。

*审查时修订：* 不需要代理的 run 按 `optional` 处理：所有代理开关都关闭、开启 `no_proxy`，
仅执行 schema 的 Migration，或按名称解封的 `ProxyUnban`。已暂停的 DailyIngestion 和 AdHocIngestion 跳过生成配置的步骤。

D11. **缺少的变量。** IndexProbe、SiteContractSentinel、CFBypassProbe 和 ProxyLoginProbe 目前没有
`PROXY_COORDINATOR_URL` 与 `PROXY_COORDINATOR_TOKEN`，必须补上。

D12. **日志打码。** 每个 URL、主机和密码都用 `::add-mask::` 登记。打码只在单个 job 内有效，
因此生成 `config.py` 时和后续 job 使用的 `restore-encrypted-config` action 中都要执行。

*审查时修订：* job 输出只要包含被打码的值，就会被 GitHub 丢弃。`true` 或 `2026` 之类的密码会导致
`paused` 标志或会话 ID 丢失。因此密码以及不含点号的主机名只作为 URL 的一部分打码。
含换行的值不打码，因为 GitHub 会对其中每一行单独打码。

## 在部署脚本中注册

```bash
# 先测试代理，再注册。可以重复执行。
curl -fsS --max-time 20 -x "$PROXY_URL" -o /dev/null https://www.cloudflare.com/cdn-cgi/trace
jq -n --arg name "$PROXY_NAME" --arg http "$PROXY_URL" '{name: $name, http: $http}' |
  curl -fsS -X POST "$PROXY_COORDINATOR_URL/proxy_pool" \
    -H "Authorization: Bearer $PROXY_REGISTER_TOKEN" \
    -H 'Content-Type: application/json' --data @-
```

这段内容会写入 handbook。CF bypass 容器仍像现在一样单独部署。

## 目标、非目标与反目标

- **非目标：** 由 coordinator 做健康检查、run 期间更新名册、Web 前端页面、每个代理单独的 CF bypass 端口、
  改动使用手写 `config.py` 的本地或 Docker 部署。
- **反目标：** 因代理池没加载而悄悄直连的 run；在 dashboard、日志或错误信息中出现完整代理 URL。

## 后果

### 正面

- 新增代理只需填一次表单或调用一次脚本，不用重写 secret。
- 所有 workflow 读取同一份代理池，不再互相漂移。
- 继续使用 `PROXY_POOL_JSON` 的部署不受影响。

### 负面

- 持有 `PROXY_COORDINATOR_TOKEN` 的人可以读取全部代理凭据。同一个 token 现在已经能读取 JavDB 登录 cookie。
- 注册 token 泄露后，他人可以加入不想要的代理，而恶意代理能看到或篡改未加密流量，包括 CF bypass 请求。
  面板会显示新条目；轮换 token 可阻止继续添加。
- 删除 secret 后，coordinator 宕机期间 `required` 类 workflow 无法运行。
- 丢失 `PROXY_POOL_ENCRYPTION_KEY` 就要重新录入名册。
- 使用 coordinator 但没有代理的部署必须把 `PROXY_POOL_JSON` 设为 `[]`，否则 `required` 类 workflow
  会失败，错误信息会说明这一点。
- 在两次 run 启动之间修改名册会触发现有的代理池漂移警告，警告文案需要提到名册。

## 上线步骤

1. 部署带两个新 secret 的 Worker。此时还没有任何东西读取名册。
2. 导入当前代理池：用负责人自己保存的 JSON 按文档中的循环调用 API，或通过 GUI 录入。
3. 合并 CICD 改动。secret 仍然优先，行为不变。
4. 对比名册与当前代理池的名字和顺序。
5. 删除 `PROXY_POOL_JSON`，运行 TestIngestion，检查日志中的来源和数量。恢复 secret 即可回退。

## 验证

- **Worker 测试：** D2 权限表；修改 `http` 后推导出的 `https`；`201` / `200` / `409`；校验；存储中无明文；cookie 访问时输出脱敏；
  密钥缺失或错误；主 token 轮换；顺序。
- **CICD 测试：** 优先级、显式 `[]`、不带参数则不发请求、两种失败模式、重试、打码；
  并检查每个传入 `PROXY_POOL_JSON` 的 workflow 都传了 coordinator 变量和正确的参数。

## 给实现者的说明

由实现者决定：共用加密工具放在哪里、面板的具体布局、超时时间和错误文案。需要更新 coordinator README、
中英文 handbook 和 `CONTEXT.md`（术语：代理名册 / proxy roster），并在中英文 ADR-004 中加上"部分被取代"的说明。

## 实施路线图

| 阶段 | 仓库 | 交付内容 |
| --- | --- | --- |
| Phase 1 | Proxycoordinator | 名册存储、API、注册 token、dashboard 面板 |
| Phase 2 | CICD | 配置生成器拉取、workflow 接线、打码、文档 |
| Phase 3 | 运维操作 | 导入、对比、删除 secret |

## 参考

- [ADR-004](../ADR-004-Proxy-Discovery/ADR-004-proxy-discovery-via-runner-pool-upload.zh.md)：通过 runner 上报发现代理
- [ADR-063](../../ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.zh.md)：自动选择登录代理

## 状态日志

- 2026-12-24: Proposed。构建者检查后确定：`https` 由 `http` 推导、名册上限 32 个、注册 token 只能追加，以及没有 coordinator 时的行为。
- 2026-12-24: 负责人批准，已添加实施计划。
- 2026-12-24: 完成切换。`PROXY_POOL_JSON` secret 已删除，TestIngestion 从名册读取到 14 个代理。
- 2026-12-25: Completed。DailyIngestion 使用名册中的 14 个代理运行成功。
