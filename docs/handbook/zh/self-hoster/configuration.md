# 配置参考

JAVDB AutoSpider 所有配置变量的完整参考。

主配置文件为 **`config.py`**。将 `config.py.example` 复制为 `config.py` 并填入你的值。该文件已被 git 忽略，因此凭据不会被提交。

Web API 和 Docker 的环境变量在[第 16 节](#16-环境变量)中介绍。

---

## 目录

1. [Git 配置](#1-git-配置)
2. [qBittorrent 配置](#2-qbittorrent-配置)
3. [SMTP / 邮件](#3-smtp--邮件)
4. [Proxy 配置](#4-proxy-配置)
5. [CloudFlare 绕过](#5-cloudflare-绕过)
6. [爬虫配置](#6-爬虫配置)
7. [JavDB 登录](#7-javdb-登录)
8. [AI 运维诊断](#8-ai-运维诊断)
9. [日志](#9-日志)
10. [解析 / 洗版](#10-解析--洗版)
11. [文件路径 / 数据库路径](#11-文件路径--数据库路径)
12. [PikPak](#12-pikpak)
13. [Rclone / 去重](#13-rclone--去重)
14. [qBittorrent 文件过滤器](#14-qbittorrent-文件过滤器)
15. [媒体闭环](#15-媒体闭环)
16. [环境变量](#16-环境变量)

---

## 1. Git 配置

用于将报告和历史文件推送到 GitHub 仓库。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `GIT_USERNAME` | `str` | `''` | GitHub 用户名。 |
| `GIT_PASSWORD` | `str` | `''` | GitHub 密码或个人访问令牌（PAT）。建议使用具有 `repo` 权限的 PAT 而非密码。在 *GitHub Settings > Developer settings > Personal access tokens* 中生成。 |
| `GIT_REPO_URL` | `str` | `''` | 仓库的完整 HTTPS 克隆 URL，例如 `https://github.com/user/repo.git`。 |
| `GIT_BRANCH` | `str` | `'main'` | 推送的目标分支。 |

---

## 2. qBittorrent 配置

控制上传器如何连接 qBittorrent Web UI 并添加种子。

### 主实例

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `QB_URL` | `str` | `''` | qBittorrent Web UI 的完整 URL（含协议），例如 `https://192.168.1.100:8080`。如果省略协议，应用会先尝试 HTTPS，失败后自动重试 HTTP。 |
| `QB_ALLOW_INSECURE_HTTP` | `bool` | `False` | 当任一已配置 qB URL 使用 `http://` 时设置为 `True`。验证时必需；`config_generator` 在基于任一 HTTP URL 生成时会自动设置。对于 `ReconcileLibrary.yml` GitHub Actions，请设置仓库 Variable `QB_ALLOW_INSECURE_HTTP`；工作流会将其作为 `VAR_QB_ALLOW_INSECURE_HTTP` 传给生成的运行时配置。 |
| `QB_VERIFY_TLS` | `bool` | `True` | 连接 qBittorrent 时是否验证 TLS 证书。自签名证书请设为 `False`。对于 `ReconcileLibrary.yml` GitHub Actions，请设置仓库 Variable `QB_VERIFY_TLS`；工作流会将其作为 `VAR_QB_VERIFY_TLS` 传给生成的运行时配置。留空则保持 `True`。 |
| `QB_USERNAME` | `str` | `''` | qBittorrent Web UI 用户名。 |
| `QB_PASSWORD` | `str` | `''` | qBittorrent Web UI 密码。 |

### 种子设置

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `TORRENT_CATEGORY` | `str` | `'Daily Ingestion'` | 每日模式下添加种子时分配的分类。 |
| `TORRENT_CATEGORY_ADHOC` | `str` | `'Ad Hoc'` | 临时模式下添加种子时分配的分类。 |
| `TORRENT_SAVE_PATH` | `str` | `''` | 自定义下载保存路径。留空则使用 qBittorrent 默认路径。 |
| `AUTO_START` | `bool` | `True` | 添加后立即开始下载。设为 `False` 则以暂停状态添加。 |
| `SKIP_CHECKING` | `bool` | `False` | 添加种子时跳过哈希校验。 |

### 临时实例（可选）

专用于临时抓取的第二个 qBittorrent 实例。配置后，`pikpak_bridge` 和采集结果对账轮次会同时扫描主实例和临时实例。对账会在每个已配置实例上扫描所有选定分类，而不会把临时实例限制为 "Ad Hoc" 分类。如果任一已配置实例无法构造、登录或读取，对账会以退出码 `2` 结束，保留已经成功的观测，并跳过该轮次全部基于缺失的 `stalled` / `failed` 推断。

`QB_ALLOW_INSECURE_HTTP` 同时适用于两个 qB URL，默认值为 `False`。当任一已配置 URL 显式使用 `http://` 时，生成的配置会启用该项；显式设置 `QB_ALLOW_INSECURE_HTTP=False` 仍具有最高优先级，并会拒绝 HTTP 端点，而不会静默降低安全策略。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `QB_URL_ADHOC` | `str` | `''` | 临时 qBittorrent 实例的 URL。留空则禁用。 |
| `QB_USERNAME_ADHOC` | `str` | `''` | 临时实例的用户名。为空时回退到 `QB_USERNAME`。 |
| `QB_PASSWORD_ADHOC` | `str` | `''` | 临时实例的密码。为空时回退到 `QB_PASSWORD`。 |

### 连接设置

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `REQUEST_TIMEOUT` | `int` | `30` | qBittorrent API 请求的超时时间（秒）。对于 `ReconcileLibrary.yml` GitHub Actions，请设置仓库 Variable `REQUEST_TIMEOUT`；工作流会将其作为 `VAR_REQUEST_TIMEOUT` 传给生成的运行时配置。 |
| `DELAY_BETWEEN_ADDITIONS` | `int` | `1` | 连续添加种子之间的延迟（秒）。 |

---

## 3. SMTP / 邮件

邮件通知设置。流水线运行后会发送新种子摘要通知。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `SMTP_SERVER` | `str` | `'smtp.gmail.com'` | SMTP 服务器主机名。 |
| `SMTP_PORT` | `int` | `587` | SMTP 服务器端口。Gmail 默认使用 `587`（STARTTLS），或使用 `465`（SSL）。 |
| `SMTP_USER` | `str` | `''` | SMTP 登录用户名（通常是你的邮箱地址）。 |
| `SMTP_PASSWORD` | `str` | `''` | SMTP 登录密码。对于 Gmail，请使用应用专用密码（先启用两步验证，然后在 *Google Account > Security > App passwords* 中生成）。 |
| `EMAIL_FROM` | `str` | `''` | 通知邮件中显示的发件人地址。 |
| `EMAIL_TO` | `str` | `''` | 通知邮件的收件人地址。 |

### 通知后端（Notification Backends — ADR-039）

管道运行通知会扇出到一个或多个由 `NOTIFY_BACKENDS` 选择的可插拔后端，并提供按后端的故障隔离——某个后端失败不会阻塞其他后端。`email` 后端发送完整的 HTML 报告（见上）；任何其它 active 后端（如 `telegram`）收到一份精简的运行摘要。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `NOTIFY_BACKENDS` | `list[str]` \| `str` | `['email']` | 启用的通知后端，按顺序尝试。默认仅 email，因此现有配置行为不变。接受列表（`['email', 'telegram']`）或逗号分隔字符串（`'email, telegram'`）。设为 `['telegram']` 可完全禁用邮件报告。未注册或未配置的后端会被跳过并在返回结果中标记为失败（`NotifyResult(ok=False)`）。 |
| `TELEGRAM_BOT_TOKEN` | `str` | `''` | 来自 [@BotFather](https://t.me/BotFather) 的 Telegram bot token。当启用 `'telegram'` 时必填。 |
| `TELEGRAM_CHAT_ID` | `str` | `''` | bot 发送消息的目标 chat 或 channel id（如 `-1001234567890`）。当启用 `'telegram'` 时必填。 |

**启用 Telegram：** 通过 @BotFather 创建 bot 获取 token，获取你的 chat id（给 bot 发条消息，然后读取 `https://api.telegram.org/bot<token>/getUpdates`），设置上述两个值，并将 `'telegram'` 加入 `NOTIFY_BACKENDS`：

```python
NOTIFY_BACKENDS = ['email', 'telegram']
TELEGRAM_BOT_TOKEN = '123456:ABC-DEF...'
TELEGRAM_CHAT_ID = '987654321'
```

管道通知步骤（`apps.cli.notify.email`）经由该扇出路由：`email` 后端保留完整的 HTML 报告，二级后端（如 Telegram）收到运行结论加精简摘要。当 `email` 不在 `NOTIFY_BACKENDS` 中时，仍会计算报告用于生成摘要，但抑制 SMTP 发送，且退出码反映二级扇出而非邮件投递。

### 下载器后端（Downloader Backend — ADR-039）

控制示例 CLI（`apps.cli.download.add`）将 add-torrent 调用发往哪个 torrent 客户端。单选互斥——同一时刻只有一个后端处于 active 状态。默认 `'qb'`，现有部署行为不变。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `DOWNLOADER_BACKEND` | `str` | `'qb'` | active 下载器后端。`'qb'` 路由至 qBittorrent（现有 client）。`'transmission'` 经 JSON-RPC 路由至 Transmission。未知值在 dispatch 时即返回 `DownloadResult(ok=False)`。 |
| `TRANSMISSION_HOST` | `str` | `'192.168.1.10'` | Transmission 守护进程主机。仅在 `DOWNLOADER_BACKEND = 'transmission'` 时使用。 |
| `TRANSMISSION_PORT` | `int` | `9091` | Transmission RPC 端口（默认 9091）。 |
| `TRANSMISSION_USERNAME` | `str` | `''` | Transmission RPC 用户名。若未启用认证则留空。 |
| `TRANSMISSION_PASSWORD` | `str` | `''` | Transmission RPC 密码。 |
| `TRANSMISSION_DOWNLOAD_DIR` | `str` | `'/downloads'` | 每次 torrent-add 传给 Transmission 的默认保存目录。 |

**切换至 Transmission：**

```python
DOWNLOADER_BACKEND = 'transmission'
TRANSMISSION_HOST = '192.168.1.10'
TRANSMISSION_PORT = 9091
TRANSMISSION_USERNAME = 'admin'
TRANSMISSION_PASSWORD = 'secret'
TRANSMISSION_DOWNLOAD_DIR = '/media/downloads'
```

> **注意：** `DOWNLOADER_BACKEND` 仅控制示例 CLI。主管道上传路径（`apps.cli.qb.uploader`）在 Phase 2 中仍为 qB 专用。

### 磁力来源 / 索引器（Magnet Sources / Indexers — ADR-054 WS3）

外部磁力聚合在服务端执行，并且仅支持 Python 后端。只有当
`MAGNET_SOURCES` 非空时，`magnet_aggregation` capability 才为 true；
Cloudflare Worker 后端固定报告 false。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `MAGNET_SOURCES` | `list[str]` \| `str` | `[]` | active 外部磁力索引器，按 fan-out 查询。默认空列表表示功能关闭。接受列表（`['javbus', 'sukebei']`）或逗号分隔字符串（`'javbus, sukebei'`）。 |
| `JAVBUS_BASE_URL` | `str` | `'https://www.javbus.com'` | JAVBUS 索引器 base URL。仅在使用可信镜像时覆盖。 |
| `SUKEBEI_BASE_URL` | `str` | `'https://sukebei.nyaa.si'` | Sukebei 索引器 base URL。仅在使用可信镜像时覆盖。 |
| `MAGNET_SOURCES_USE_PROXY` | `bool` | `True` | 让索引器请求走已配置的 proxy pool。推荐开启，因为服务端访问外部索引器可能带来封禁或法律 / 服务条款风险。避免高频抓取。 |
| `MAGNET_SOURCE_TIMEOUT_SECONDS` | `float` | `10.0` | 外部索引器 fan-out 中每个 source 的 wall-clock 时间预算。慢 source 会返回 timeout 结果，不阻塞更快的 source。 |

---

## 4. Proxy 配置

### Proxy 模式

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `PROXY_MODE` | `str` | `'pool'` | 控制 proxy 的使用方式。**`'pool'`**（默认）—— 使用 `PROXY_POOL` 中的所有 proxy，自动故障转移。**`'single'`** —— 仅使用 `PROXY_POOL` 中的第一个 proxy。**`'None'`** —— 完全禁用 proxy（直连）。 |

### Proxy 池

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `PROXY_POOL` | `list[dict]` | *（见下方）* | Proxy 字典列表。每个条目包含 `name`（可选；未设置时，spider 使用 `proxy-` 加主机和端口的哈希值）、`http` 和 `https` 键。`single` 模式下仅使用第一个条目。`pool` 模式下所有条目参与自动故障转移。支持的协议：`http://`、`https://`、`socks5://`（需要 `pip install requests[socks]`）。认证 proxy 使用 `http://user:pass@host:port` 格式 —— 密码中的特殊字符需要 URL 编码（例如 `@` 编码为 `%40`）。 |
| `PROXY_POOL_MAX_FAILURES` | `int` | `3` | 当前会话中 proxy 被封禁前的最大连续失败次数。封禁记录仅存于内存中（会话范围），每次新运行时重置。仅在 `PROXY_MODE = 'pool'` 时生效。 |

**默认 `PROXY_POOL` 结构：**

```python
PROXY_POOL = [
    {
        'name': 'Main-Proxy',
        'http': 'http://127.0.0.1:7890',
        'https': 'http://127.0.0.1:7890'
    },
    {
        'name': 'Backup-Proxy-1',
        'http': 'http://127.0.0.1:7891',
        'https': 'http://127.0.0.1:7891'
    },
]
```

### 旧版 Proxy 设置（已弃用）

为向后兼容而保留。如果设置了这些变量，它们会覆盖 `PROXY_POOL` 中的第一个条目。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `PROXY_HTTP` | `str \| None` | `None` | 已弃用。请改用 `PROXY_POOL`。 |
| `PROXY_HTTPS` | `str \| None` | `None` | 已弃用。请改用 `PROXY_POOL`。 |

### Proxy 模块控制

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `PROXY_MODULES` | `list[str]` | `['spider']` | 在自动模式下哪些模块通过 proxy 路由流量。可用模块：`'spider'`（所有 JavDB 请求，包括登录/会话刷新）、`'qbittorrent'`（qBittorrent Web UI API）、`'pikpak'`（PikPak 桥接 API）。使用 `['all']` 代理所有模块，或使用 `[]` 默认禁用所有模块的 proxy。CLI 标志 `--use-proxy` / `--no-proxy` 可按运行覆盖此设置。 |

### Proxy Coordinator（Cloudflare Worker）

跨运行器的 proxy 协调，用于限流同步、封禁共享、登录状态和影片认领互斥锁。两者都留空即可禁用。

在 GitHub Actions 中，设置仓库变量 `PROXY_COORDINATOR_URL` 和 Secret `PROXY_COORDINATOR_TOKEN`；`config_generator` 会将它们写入 `config.py`。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `PROXY_COORDINATOR_URL` | `str` | `''` | Cloudflare Worker proxy coordinator 的 URL。 |
| `PROXY_COORDINATOR_TOKEN` | `str` | `''` | 用于 proxy coordinator 认证的 Bearer token。 |

### 影片认领互斥锁

每日互斥锁，防止并发运行器之间的重复工作。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `MOVIE_CLAIM_ENABLED` | `str` | `'auto'` | 三态控制（不区分大小写，自动去除空格）。**`'auto'`**（默认）—— 仅当 Runner Registry 报告有足够的活跃运行器时才挂载认领互斥锁（由 Worker 变量 `MOVIE_CLAIM_MIN_RUNNERS` 控制，默认为 2）。单运行器部署零开销。**`'true'` / `'1'` / `'yes'`** —— 强制启用，无条件挂载。在混合部署窗口期很有用。**`'false'` / `'0'` / `'no'` / `''`** —— 强制禁用，等同于"未配置 coordinator"。注意：*未设置*默认为 `'auto'`；*空字符串*是显式的强制禁用。通过 `config_generator` 从 GH Variable `MOVIE_CLAIM_ENABLED` 获取。 |

### Runner Registry

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `RUNNER_REGISTRY_ENABLED` | `str` | `'false'` | 当为 `'true'` 时，爬虫在启动时向 Cloudflare `RunnerRegistry` Durable Object 注册自身，每 60 秒发送心跳，退出时注销。这使得运行对等方可以发现该运行，用于 MovieClaim 自动挂载/卸载、proxy 池漂移检测和队列汇总。通过 `config_generator` 从 GH Variable `RUNNER_REGISTRY_ENABLED` 获取。 |

---

## 5. CloudFlare 绕过

[CloudflareBypassForScraping](https://github.com/sarperavci/CloudflareBypassForScraping) 服务的配置。该服务必须部署在每台 proxy 服务器上。所有 proxy 默认使用
`CF_BYPASS_SERVICE_PORT`，除非 `CF_BYPASS_PORT_MAP` 为该 proxy 覆盖了端口 ——
因此各主机并不需要都监听同一个端口。

请求使用 CloudflareBypassForScraping 的 URL 参数接口 ——
`GET {service_url}/html?url={urlencoded_target}` —— 且不携带任何自定义请求头。完整协议
见 [CloudFlare 绕过](cloudflare-bypass.md#请求协议)。

完整的服务 URL 在运行时动态构建：
- 无 proxy：`http://localhost:{CF_BYPASS_SERVICE_PORT}`
- 使用 proxy 池：`http://{PROXY_IP}:{CF_BYPASS_SERVICE_PORT}`（使用当前 proxy 的 IP）
- 使用 proxy 池**且** `CF_BYPASS_VIA_PROXY=True`：经由当前 proxy 转发到
  `http://127.0.0.1:{CF_BYPASS_SERVICE_PORT}` —— 使绕过服务可仅绑定回环地址。

以上三种情况使用的端口都是 `CF_BYPASS_SERVICE_PORT`，除非该 proxy 的 IP 出现在
`CF_BYPASS_PORT_MAP` 中 —— 此时以映射值为准，且只影响该 proxy。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `CF_BYPASS_SERVICE_PORT` | `int` | `8000` | CloudFlare 绕过服务监听的端口。必须与服务 `docker-compose.yml` 中配置的端口一致。 |
| `CF_BYPASS_ENABLED` | `bool` | `True` | 绕过层的总开关。为 `False` 时跳过所有绕过尝试，受验证保护的页面会直接在直连路径上失败。由 GH 变量 `CF_BYPASS_ENABLED` 提供。 |
| `CF_BYPASS_VIA_PROXY` | `bool` | `False` | 为 `True` 时，通过当前 proxy 隧道转发到 `127.0.0.1:{port}` 来访问该 proxy 的绕过服务，而非直接拨号 `{proxy_ip}:{port}`。这样无需防火墙或 VPN 即可让每个绕过服务仅绑定回环地址（脱离公网）。要求 proxy 软件允许转发到 `127.0.0.1`（Clash/mihomo 默认允许；Squid 需放行 `to_localhost`）。 |
| `CF_BYPASS_PORT_MAP` | `dict` | `{}` | 以 proxy IP 为键的按 proxy 端口覆盖，例如 `{'10.0.0.5': 9001}`。只有列出的 proxy 会偏离 `CF_BYPASS_SERVICE_PORT`；主要用于灰度上线，即部分主机上的 solver 监听不同端口。由 GH 变量 `CF_BYPASS_PORT_MAP_JSON` 提供，目前没有任何工作流设置它。 |

---

## 6. 爬虫配置

控制抓取阶段的页面范围和过滤阈值。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `PAGE_START` | `int` | `1` | 起始抓取页码。 |
| `PAGE_END` | `int` | `10` | 结束抓取页码（含）。每日模式下这是**下限**而非上限——见 `PAGE_SCAN_DYNAMIC`。 |
| `PAGE_SCAN_DYNAMIC` | `bool` | `True` | 只要页面仍带有今日/昨日新种徽章，就继续扫过 `PAGE_END`，避免集中放种的日子被截断（[ADR-057](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/main/docs/design/ADR-057-Dynamic-Daily-Index-Pagination/ADR-057-dynamic-daily-index-pagination.zh.md)）。设为 `False` 则退回固定区间。自定义 URL、`--all`、`--ignore-release-date` 和 `IGNORE_RELEASE_DATE_FILTER` 下不生效。 |
| `PAGE_SCAN_MAX` | `int` | `30` | 动态扫描的硬上限。触顶会打 WARNING，因为当天新种可能已被截断。 |
| `PAGE_SCAN_STOP_AFTER` | `int` | `2` | 连续多少页没有新种徽章即结束扫描。抓取失败的页面不算作「无新种」，但连续同样页数读不出来也会结束扫描。每日模式下任何一页读不出来都会让运行失败（BFR-052）。 |
| `PHASE2_MIN_RATE` | `float` | `4.0` | Phase 2（高评分非字幕条目）中影片的最低用户评分。 |
| `PHASE2_MIN_COMMENTS` | `int` | `100` | Phase 2 中影片的最低评论数。 |
| `DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST` | `list[str]` | `['western_studio_date']` | 仅用于每日模式的 family 黑名单，在索引解析和 sentinel 计数之后应用。解析器仍会识别这些 family，而临时抓取会绕过此黑名单。在 GitHub Actions 中，将仓库 Variable `DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST_JSON` 设为 JSON 数组（例如 `[]`）即可退出静态默认值。 |
| `BASE_URL` | `str` | `'https://javdb.com'` | JavDB 基础 URL。仅在使用镜像站时更改。 |

### 硬编码黑名单

另外两个黑名单以纯 Python 常量的形式硬编码——没有环境变量或 `config.py`
覆盖项，需要修改时直接编辑源码：

- [`javdb/spider/runtime/config.py`](../../../../javdb/spider/runtime/config.py)
  中的 `BLACKLIST_CODE_KEYWORDS` —— 番号厂牌前缀（例如 `IDBD` 会匹配
  `IDBD-123`）。在索引解析阶段应用，仅限每日模式（临时/自定义 URL 抓取会绕过，
  与上方的 `DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST` 规则相同）。
- 同一文件中的 `BLACKLIST_ACTOR_NAMES` —— 需要排除的演员名字。以合成的
  `actor` / `exclude` 内容过滤规则形式，叠加在 `ContentFilterRule` 中运营者维护的规则之上
  （参见 `apps/cli/ops/content_filter.py`），因此每日模式和临时抓取的每次详情页请求都会生效，且不依赖数据库是否可用。

---

## 7. JavDB 登录

自动刷新会话 cookie 的凭据和设置。自定义 URL 抓取（如演员页面、用户观看列表）时必需。

### 凭据

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `JAVDB_USERNAME` | `str` | `''` | JavDB 邮箱或用户名。 |
| `JAVDB_PASSWORD` | `str` | `''` | JavDB 密码。 |
| `JAVDB_SESSION_COOKIE` | `str` | `''` | JavDB `_jdb_session` cookie 值。可从浏览器开发者工具（*Application > Cookies*）手动设置，或由登录脚本自动更新。 |
| `SHARE_LOGIN_SESSION` | `bool` | `True` | 所有并行详情页 worker 在直连详情页时都发送登录会话的 cookie。`False`：只有持有登录的 worker 发送。在 GitHub Actions 上设置同名的仓库变量即可。见 [JavDB 登录](javdb-login.md#在多个代理间共享会话)。 |

### 基于 GPT 的验证码识别

登录流程使用 GPT-4o Vision 识别验证码图片。支持任何 OpenAI 兼容的 API 端点（例如 `api.gpt.ge`、`api.openai.com`）。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `GPT_API_URL` | `str` | `'https://api.gpt.ge/v1/chat/completions'` | 用于验证码识别的 OpenAI 兼容 chat completions 端点。 |
| `GPT_API_KEY` | `str` | `''` | GPT 端点的 API 密钥（例如 `sk-xxx`）。留空则回退到手动验证码输入。 |

### 登录重试策略

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `LOGIN_ATTEMPTS_PER_PROXY_LIMIT` | `int` | `6` | 单个 proxy 每次运行的最大登录刷新尝试次数。全局预算初始为 `len(PROXY_POOL) * LOGIN_ATTEMPTS_PER_PROXY_LIMIT`，当 proxy 被封禁时减少。 |
| `LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH` | `int` | `3` | 触发 proxy 切换的过期会话失败次数。 |

### 登录验证

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `LOGIN_VERIFICATION_URLS` | `list[str]` | `['/users/want_watch_videos', '/users']` | 登录成功后请求的 URL，用于验证 cookie 有效性。可以是绝对 URL 或相对于 `BASE_URL` 的路径。只有所有 URL 都返回非登录响应时，登录才被视为已验证。设为 `[]` 可禁用验证（旧版行为）。 |

### 休眠调优

无论任务大小，所有任务都用同一个节奏：每个代理在抓取一页之前随机等待 8.4 到 34.4 秒，平均约 21 秒一页（[ADR-067](../../../design/ADR-067-Crawl-Pacing/ADR-067-crawl-pacing.zh.md)）。通常无需配置。

- JavDB 返回 Cloudflare 质询或 HTTP 403、429、503 时，只有对应的代理会变慢，最多 2 倍，持续 5 分钟。没有任何机制会让抓取变快。
- `VAR_MOVIE_SLEEP="min,max"`（GitHub Actions 变量为 `MOVIE_SLEEP`）可覆盖这个范围。更低的范围比任何测试过的速度都快，可能导致代理被封禁数天。
- 另有硬上限：每个代理 30 秒 3 次、5 分钟 22 次、30 分钟 110 次请求。Proxy Coordinator 会跨 runner 执行该上限；没有协调器时，每个 runner 各自执行。
- 所有冷却时间（CloudFlare、回退、登录重试）都由这个范围推算。

### 批量任务

种子质量回填和影片元数据回填抓取的页数远多于每日任务，并且与它共用代理。使用代理时，它们会在运行过程中检查以下规则：

| 条件 | 处理 |
|---|---|
| 新加坡时间 19:40 至 22:30（每日抓取和订阅监控） | 停止 |
| 任务开始以来，某个代理的请求达到 2,400 次 | 停止 |
| 任务导致某个代理被封禁 | 停止 |
| 10 分钟内 JavDB 对两个代理作出限制 | 暂停 30 分钟；第二次发生、同时涉及大部分代理，或暂停会在 19:40 之后才结束时，停止 |

停止不是错误：任务会记录原因，以退出码 0 结束，之后可再次运行以继续。如果是因封禁而停止，请先查明原因。

无论因何停止，新的运行都会从零开始计数。如果距离上次运行不足 24 小时（例如在 22:30 之后继续）：

- **种子质量回填：** 把计数传下去，在 `BackfillTorrentQuality.yml` 中填写 `requests_so_far`，或在命令行使用 `--requests-so-far`。上一次运行会打印这个值。如果已达到请求上限，请等待 24 小时。
- **影片元数据回填：** 它无法接续计数，因此请等待 24 小时。

`BackfillTorrentQuality.yml` 的每一批都是独立进程。请求数会在批次之间传递，但 JavDB 的限制信号只在单个批次内统计。

种子质量回填每抓取一批（50 部影片）才检查一次规则。只有一个代理时，这样一批约需 18 分钟；如果任务可能运行到 19:40，请调小 `--batch-size`。

---

## 8. AI 运维诊断

ADR-026 新增了一个只读运维诊断助手，用于失败的 ingestion run 和 D1 事件。Phase 1 不会执行 rollback、rerun、drift apply、qB 清理或 recovery mutation；它只收集证据、分类并持久化一条 `OpsIncidents` 记录或 JSONL 后备文件。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `OPS_DIAGNOSIS_AI_ENABLED` | `bool` | `False` | 启用可选的 AI 综合层。禁用时，确定性 detector 后备仍会产出诊断。 |
| `OPS_DIAGNOSIS_API_URL` | `str` | `''` | 可选诊断综合层使用的 OpenAI 兼容 chat completions 端点。留空则仅使用确定性后备。 |
| `OPS_DIAGNOSIS_API_KEY` | `str` | `''` | 可选诊断综合层端点的 API 密钥。除非启用 `OPS_DIAGNOSIS_AI_ENABLED`，否则请保持为空。 |
| `OPS_DIAGNOSIS_MODEL` | `str` | `'deterministic-fallback-v1'` | 写入诊断输出的模型标识。默认值说明未使用远程模型。 |
| `OPS_DIAGNOSIS_MAX_LOG_SNIPPETS` | `int` | `20` | 收集到紧凑 evidence bundle 中的最大匹配日志行数。无效值会回退到 `20`。 |

### 站点契约漂移哨兵 (Site-Contract Drift Sentinel — ADR-035)

漂移哨兵在每日索引解析期间记录每个字段的解析填充率，当某个 critical 字段塌陷时
拦截 session 提交（复用上文的 `OpsIncidents` 通道）。两个 `config.py` 开关用于调节：

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `SENTINEL_MIN_SAMPLE` | `int` | `30` | 当某次运行解析的条目少于该值时跳过漂移评估（避免小样本运行抖动）。 |
| `SENTINEL_BASELINE_WINDOW` | `int` | `14` | 软字段基线 = 最近这么多次已提交运行的填充率中位数（自校准；仅从干净运行学习）。 |

---

## 9. 日志

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `LOG_LEVEL` | `str` | `'INFO'` | 最低日志级别。可选 `DEBUG`、`INFO`、`WARNING`、`ERROR`。 |
| `SPIDER_LOG_FILE` | `str` | `'logs/spider.log'` | 爬虫模块的日志文件路径。 |
| `UPLOADER_LOG_FILE` | `str` | `'logs/qb_uploader.log'` | qBittorrent 上传器的日志文件路径。 |
| `PIPELINE_LOG_FILE` | `str` | `'logs/pipeline.log'` | 流水线编排器的日志文件路径。 |
| `EMAIL_NOTIFICATION_LOG_FILE` | `str` | `'logs/email_notification.log'` | 邮件通知的日志文件路径。 |

其他日志行为由环境变量控制（见[第 16 节](#16-环境变量)）：
`LOG_STYLE`（`compact` | `plain` | `verbose`）和
`LOG_GITHUB_GROUPS`（`on` | `off` | `auto`）。

---

## 10. 解析 / 洗版

控制哪些影片包含在报告中，以及洗版逻辑是否启用。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `IGNORE_RELEASE_DATE_FILTER` | `bool` | `False` | 为 `True` 时，解析所有带字幕标签的条目，不受发布日期限制。为 `False` 时，仅解析同时具有字幕标签和今天/昨天发布标签的条目。也可通过 CLI 标志 `--ignore-release-date` 设置。 |
| `INCLUDE_DOWNLOADED_IN_REPORT` | `bool` | `False` | 为 `True` 时，即使影片的所有种子分类已下载（标记为 `[DOWNLOADED PREVIOUSLY]`），仍将其包含在报告中。为 `False` 时，跳过已全部下载的影片。 |
| `ENABLE_REDOWNLOAD` | `bool` | `False` | 启用洗版模式。启用后，爬虫会检查同分类种子是否显著大于之前下载的版本，并触发重新下载。普通破解种子遇到 LTX 版本时也会升级，不比较体积。 |
| `REDOWNLOAD_SIZE_THRESHOLD` | `float` | `0.30` | 洗版的大小增长阈值。`0.30` 表示新种子必须至少比现有种子大 30% 才能触发洗版。仅在 `ENABLE_REDOWNLOAD = True` 时生效。 |

---

## 11. 文件路径 / 数据库路径

除非给出绝对路径，否则所有路径相对于仓库根目录。

### 目录

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `REPORTS_DIR` | `str` | `'reports'` | 所有报告、历史文件和数据库的根目录。 |
| `DAILY_REPORT_DIR` | `str` | `'reports/DailyReport'` | 每日 CSV 报告的输出目录。报告存储在 `YYYY/MM/` 子目录中。 |
| `AD_HOC_DIR` | `str` | `'reports/AdHoc'` | 临时 CSV 报告的输出目录。报告存储在 `YYYY/MM/` 子目录中。 |

### 数据库文件

系统使用三个独立的 SQLite 数据库，以实现并发和隔离。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `HISTORY_DB_PATH` | `str` | `'reports/history.db'` | 历史数据库路径，包含 `MovieHistory` 和 `TorrentHistory` 表。 |
| `REPORTS_DB_PATH` | `str` | `'reports/reports.db'` | 报告数据库路径，包含 `ReportSessions`、`ReportMovies`、`ReportTorrents`、`SpiderStats`、`UploaderStats` 和 `PikpakStats` 表。 |
| `OPERATIONS_DB_PATH` | `str` | `'reports/operations.db'` | 操作数据库路径，包含 `RcloneInventory`、`DedupRecords` 和 `PikpakHistory` 表。 |

### 旧版文件

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `PARSED_MOVIES_CSV` | `str` | `'parsed_movies_history.csv'` | 旧版已解析影片 CSV 的文件名（存储在 `REPORTS_DIR` 中）。 |

---

## 12. PikPak

PikPak 云下载桥接的配置。桥接从 qBittorrent 读取磁力链接并将其作为离线下载提交到 PikPak。

只有在 PikPak 报告离线任务完成后，才会从 qBittorrent 删除该种子（及其文件）。每个被接受的任务都会先在
`PikpakHistory` 中记录为 `submitted`（含任务 id），然后才会在 qBittorrent 中暂停或删除任何内容。任务完成前种子保持暂停。桥接会在最后一次提交 30 秒后检查一次新任务，其余的由之后每次运行重新检查——完成 → 从 qBittorrent 删除并标记
`success`，失败 → 恢复种子并标记 `failed`。提交后 7 天仍未完成的任务按失败处理（恢复种子），且该种子不会再次提交到 PikPak，而是留在 qBittorrent 中。例外：若超期是在 PikPak 任务列表无法读取时记录的，或记录的任务 phase 为空，下次运行仍会再提交（并暂停）一次。PikPak 任务以 `File deleted` 失败（文件在 PikPak 里被删除）的种子同样不会再次提交，而是留在 qBittorrent 中。重新添加同一种子不会改变这一点。要重试，请为该 hash 追加一条更新的 `PikpakHistory` 行（例如 `TransferStatus` 为 `failed`、`ErrorMessage` 为 `manual retry`）；若改为删除该 `failed` 行，较早的 `submitted` 行会重新生效，只会以同样的方式再次失败。
以 `Task connection timeout` 失败的种子也不会再次提交，而是由另一个种子[替换](../developer/history-system.md#死种替换)（仅数据库模式）。任何提交失败也会恢复种子，因此不会有种子在没有待处理 PikPak 任务的情况下一直暂停。
如果某个 `submitted` 任务在所有 qBittorrent 实例上都已没有副本，且 PikPak 报告该任务已完成，会直接标记为 `success`；PikPak 未确认完成的保持 `submitted`。此处只更新数据库，不更新 CSV 历史。

qBittorrent 副本删除后，该种子的 `AcquisitionOutcome` 行变为 `offloaded`（不是 `completed`）。
只存在于 PikPak 的副本不会放行待执行的 dedup 清理：只有替代副本出现在 rclone 库存中（并在远端确认）后，
旧的 GDrive 文件夹才会被清理。在 D1 迁移 `2026_11_22_acquisition_outcome_offloaded_state.sql`
应用前，D1 会拒绝 `offloaded`；此时 bridge 改为撤销该行的完成记录（清除 `completed_at`；`completed`
行变为 `failed`）。只有撤销本身失败才会让 bridge 失败（exit 1）。若两次写入都失败（例如 D1 不可达），
清理门槛仍会忽略该行：最新一条 `PikpakHistory` 记录为 `submitted` 或 `success`、或曾有 `success` 记录（其 qB 副本已删除）的种子，永远不算已完成的替代种子。
该兜底只看得到 D1 中的 `PikpakHistory` 记录：非严格 dual 模式下只写入 SQLite 的 `submitted` 记录不在保护范围内
（dual 模式仅用于迁移验证，不应执行真实删除）。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `PIKPAK_EMAIL` | `str` | `''` | PikPak 账户邮箱。 |
| `PIKPAK_PASSWORD` | `str` | `''` | PikPak 账户密码。 |
| `PIKPAK_LOG_FILE` | `str` | `'logs/pikpak_bridge.log'` | PikPak 桥接操作的日志文件路径。 |
| `PIKPAK_REQUEST_DELAY` | `int` | `2` | PikPak 离线下载请求之间的延迟（秒），以避免触发频率限制。 |
| `PIKPAK_ROOT_FOLDER` | `str` | `'/Javdb_AutoSpider'` | PikPak 离线下载的根文件夹。种子存储在 `{PIKPAK_ROOT_FOLDER}/{qB category}` 下，例如 qBittorrent 分类为 "Ad Hoc" 的种子存放在 `/Javdb_AutoSpider/Ad Hoc`。缺失的文件夹会自动创建。可在运行时通过 `--root-folder` 或 GitHub Variable `PIKPAK_ROOT_FOLDER` 覆盖。 |
| `LTX_ED2K_ENABLED` | `bool` | `False` | 把 JavDB 上只有 `ed2k://` 链接的 LTX 资源排入队列，供 [`apps.cli.pikpak.ltx_ed2k`](../developer/cli-reference.md#ltx-ed2k-链接) 提交。只对登录 JavDB 状态下抓取的详情页有效。 |

### aMule

通过 amuleapi（aMule 3.1 起自带的 REST 服务）把 `ed2k://` 链接交给 aMule。
由 [`apps.cli.amule.*`](../developer/cli-reference.md#amule) 使用；[LTX ed2k 链接](../developer/cli-reference.md#ltx-ed2k-链接) 也会先交给它，再考虑 PikPak。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `AMULE_API_URL` | `str` | `''` | amuleapi 的地址，例如 `https://amule.example.com`。末尾的 `/api/v1` 可写可不写。必须是 `https://`，只有 localhost 可用 `http://`。 |
| `AMULE_API_PASSWORD` | `str` | `''` | amuleapi 的**管理员**密码，不是外部连接（EC）密码。 |

- 请使用 aMule 3.2.0 或更高版本：它修复了远程控制端口的安全问题。
- amuleapi 没有 TLS。请让它只监听 localhost，并在前面放 HTTPS 反向代理或隧道。
- 不要把外部连接端口（4712）或 amuleweb（4711）暴露到公网。
- 如果想把这些下载放进单独的目录，请在 aMule 中新建名称完全为 `JavDB LTX` 的分类并设置目录，新链接会放入该分类。没有该分类时，进入默认分类。
- 提交记录写入 `PikpakHistory`，状态为 `amule_submitted`、`amule_success` 或 `amule_failed`，因此 PikPak 队列页面也会列出它们。

---

## 13. Rclone / 去重

Google Drive 库存扫描和重复文件清理的设置。

### Rclone

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `RCLONE_CONFIG_BASE64` | `str` | `''` | Base64 编码的 `rclone.conf` 内容。生成方式：`base64 -w0 ~/.config/rclone/rclone.conf`。 |
| `RCLONE_FOLDER_PATH` | `str` | `'gdrive:/...'` | `remote:path` 格式的库根路径，例如 `'gdrive:/Movies/JAV-Sync'`。必须包含目录：未设置或仅为 `'gdrive:'` 都会被拒绝。传入 `--root-path`（WeeklyDedup / RcloneManager 的 `root_path`）时，它必须指向同一个 remote 和目录（忽略斜杠），否则运行以 exit 1 结束。清除执行器（`--execute`、inventory purge）在该目录于远程不存在时，会在清除任何内容之前以 exit 1 结束。`root_path` 留空（默认）时，WeeklyDedup 和 RcloneManager 使用本变量。 |

### 去重

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `RCLONE_INVENTORY_CSV` | `str` | `'rclone_inventory.csv'` | Rclone 库存 CSV 的文件名（存储在 `REPORTS_DIR` 中）。 |
| `DEDUP_CSV` | `str` | `'dedup.csv'` | 去重记录的文件名（存储在 `REPORTS_DIR` 中，跨运行持久化）。 |
| `DEDUP_LOG_FILE` | `str` | `'logs/rclone_dedup.log'` | Rclone 去重执行器的日志文件路径。 |

---

## 14. qBittorrent 文件过滤器

文件过滤器将种子中的小文件（NFO、样本、截图等）设为"不下载"优先级。对于刚添加的种子，它会最多等待 90 秒让 qBittorrent metadata 就绪后再过滤。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `QB_FILE_FILTER_MIN_SIZE_MB` | `int` | `100` | 最小文件大小（MB）。小于此阈值的文件将被设为"不下载"优先级，外置字幕文件除外。 |
| `QB_FILE_FILTER_LOG_FILE` | `str` | `'logs/qb_file_filter.log'` | 文件过滤器脚本的日志文件路径。 |

### 种子质量证据 (ADR-024)

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `TORRENT_QUALITY_EVIDENCE_ENABLED` | `bool` | `False` | 为生产选中/最近添加且 qBittorrent metadata 可用的种子启用影子证据采集。 |
| `TORRENT_QUALITY_POLICY_MODE` | `str` | `'shadow'` | Phase 1 只接受 `shadow` 语义；`assist` 和 `enforce` 为后续阶段保留。 |
| `TORRENT_QUALITY_CATEGORIES` | `str` | `''` | 可选：要扫描的 qBittorrent 分类 JSON 数组，例如 `'["Daily Ingestion"]'`。直接运行时为空会跳过采集，而不是扫描所有分类。 |

参见[种子质量证据](../ops/torrent-quality-evidence.md)。

---

## 15. 媒体闭环

ADR-033 Phase 1 会记录采集结果，并使用实时 qBittorrent 状态做对账。CLI
标志 `--stalled-after-days` 可覆盖单次对账运行的配置默认值。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `RECONCILE_STALLED_DAYS` | `int` | `7` | 正整数。活跃的 `queued` / `downloading` outcome 如果超过该天数未在 qB 中被观测到，会变为 `stalled`；超过 2 倍窗口后会变为 `failed`。请按环境中最慢的预期 qB 下载耗时调优。 |

---

## 16. 环境变量

这些变量在 `.env` 文件中设置，而非 `config.py`。

### 16.1 根目录 `.env`（Docker / cron 入口脚本）

在仓库根目录的 `.env.example` 中定义。**裸 uvicorn 不会自动加载此文件** ——
`apps/api/services/context.py` 故意去掉了 `load_dotenv`，以避免陈旧的 `.env`
条目静默覆盖新写入的 `config.py` 值（见 `apps/api/infra/auth.py::_resolve`，
优先级为 `env > config.py > override store > default`）。

此文件的消费者：

- **Docker Compose**（`docker/docker-compose*.yml`）—— `env_file: ../.env`
  和 `environment:` 块会把变量展开到容器环境，FastAPI 进程再通过
  `os.environ` 读取。
- **Cron 入口脚本**（`docker-entrypoint.sh`）—— 直接 source 此文件。

如果不使用 Docker 自托管，请把 Web API / 管理控制台相关变量放在 `config.py`
中（参见 `config.py.example` § "API CONSOLE / BACKEND SERVICE"），或者在启动
uvicorn 之前 `export VAR=...`。

#### Web API / 管理控制台（Docker / shell export）

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `API_SECRET_KEY` | `str` | *（无）* | JWT 签名密钥。**生产环境必需。** 生成方式：`openssl rand -base64 48`。 |
| `ADMIN_USERNAME` | `str` | `'admin'` | Web 控制台的管理员用户名。 |
| `ADMIN_PASSWORD` | `str` | *（无）* | 管理员密码（明文）。与 `ADMIN_PASSWORD_HASH` 互斥。 |
| `ADMIN_PASSWORD_HASH` | `str` | *（无）* | 管理员密码的预计算 bcrypt 哈希。`ADMIN_PASSWORD` 的替代方案。 |
| `READONLY_USERNAME` | `str` | *（无）* | 可选的只读用户名。 |
| `READONLY_PASSWORD` | `str` | *（无）* | 可选的只读用户密码。 |
| `SECRETS_ENCRYPTION_KEY` | `str` | *（无）* | 用于在存储时加密敏感配置值的 Fernet 密钥。生成方式：`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`。 |

#### 已保存的 API 覆盖与本地任务启动

API 只会把通过配置端点显式变更的字段保存到
`reports/api_config_store.json`，绝不会重新生成 `config.py`。该文件采用带版本的显式
覆盖封套（`version`、`overrides` 和可选的 `legacy`）。下一次稀疏 API 保存若遇到较旧的
无版本密集快照，会把该快照保留到 `legacy`，但只激活本次保存实际变更的字段。这刻意阻止
含义不明确的旧快照在子进程中静默覆盖 `config.py`，但不会丢弃其中已存储的值。
已存在但不受支持的 `version` 不是旧版：API 会在 `Popen` 前验证该 store，且显式选择加入的
子进程 `cfg()` 会抛出已脱敏的错误，不会回退到 `config.py` 或默认值。读取与写入都会拒绝该文件且不修改其字节。
为保持此前由 API 管理的部署可启动，API 只会把 `legacy` 中已声明的认证键
（`API_SECRET_KEY`、管理员/只读用户名、密码及密码哈希）作为只读回退读取；这些值和无关的密集
默认值绝不会提升为子进程 `overrides`。受支持认证键的加密值使用与子进程配置相同的
`SECRETS_ENCRYPTION_KEY` Fernet 语义；无效密钥或密文会失败关闭，不会作为值继续回退。
只有真正不存在且被显式选择的 store 才采用文档中的稀疏回退；一旦所选路径存在，操作
系统读取失败、无效 JSON、顶层不是映射，或 version-1 中已出现的 `overrides` 或 `legacy`
成员不是映射，都是损坏 store：父进程启动校验和显式选择加入的子进程都会在
读取 `config.py` 或默认值前抛出同一个已脱敏的稳定错误，且源字节保持不变。
只有进程被显式传入 `JAVDB_API_CONFIG_STORE_PATH` 时，`cfg()` 才会读取该 store。这将 store 优先级限定
在 Python API 启动的 pipeline 或 spider 子进程；手工 CLI 和 API 进程仍读取
`config.py`，除非显式选择加入。未通过 API 保存的字段（包括 API schema 之外的
自定义字段）仍从 `config.py` 读取。

选择加入的子进程首次调用 `cfg()` 时会解析一份 store 快照，并在该进程的其余生命周期
使用该快照，因此关联读取不会混用两个 store 版本。没有应用层 provider 时，其 core
runtime-config accessor 也使用同一快照；延迟 cookie 同步因此不能安装实时 store reader
或在任务期间变更网络设置。之后由 API 启动的任务是新进程，会读取当前版本。

API 启动的每个 Python 子进程（包括公开 `POST /api/jobs/spider` 路由、pipeline 任务及健康检查/login CLI）只会传入受保护 store 的路径，不会在
命令行中放入配置快照或密钥值。一个仅所有者的跨进程锁覆盖 API 配置变更、直接保存 cookie
和子进程刷新所进行的完整读-改-写事务，稀疏更新不会互相覆盖。该 store 原子写入并设为
仅所有者权限。在 POSIX 上该锁使用 `flock`；在 Windows 上使用 `msvcrt` 字节范围锁。
若两个平台原语都不可用，写入会失败关闭，而不会确认不安全的更新。非空但无效的
`SECRETS_ENCRYPTION_KEY` 只会拒绝本请求新增或替换的敏感
字段，而不会产生子进程无法读取的密文。无关稀疏保存会保留既有明文、旧版条目及不透明加密
密文。只要条目包含 `enc` 键就属于加密项，而不仅限于 payload 为真值：格式错误的假值
payload 会在无关稀疏保存中保持不透明和字节精确，且下一次显式选择加入的子进程仍会
失败关闭。这个本地 Python 启动契约不改变独立 Worker 后端、存储后端选择、API 认证优先级（`env > config.py >
override store > default`）或 API 配置响应的脱敏策略。

如果由 API 启动的并行 pipeline 或 spider 刷新 JavDB 会话，协调器只会在每个固定登录
验证页均成功后，经由同一个受保护的稀疏写入更新任一持久化 cookie 目标（`config.py`
和其显式 store 覆盖）。验证失败会清除当前运行处理器，且绝不持久化被拒绝的 cookie，
因此后续子进程无法在已修复的 `config.py` 之前重新读取它。未设置
`JAVDB_API_CONFIG_STORE_PATH` 的手工 CLI 仍只更新 `config.py`。
若允许的 store 写入失败，成功登录会记录不含密钥的诊断，仍为当前运行安装并返回新 cookie，
并保留既有的 `config.py` 更新/直接 cookie 回退。

#### Docker 定时任务调度

所有 cron 表达式使用标准五字段格式：`MINUTE HOUR DAY MONTH WEEKDAY`。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `CRON_SPIDER` | `str` | `'0 3 * * *'` | 每日爬虫任务的 cron 调度（默认：凌晨 3:00）。 |
| `SPIDER_COMMAND` | `str` | *（见 .env.example）* | 爬虫 cron 任务执行的 Shell 命令。 |
| `CRON_PIPELINE` | `str` | `'0 4 * * *'` | 流水线任务的 cron 调度（默认：凌晨 4:00）。 |
| `PIPELINE_COMMAND` | `str` | *（见 .env.example）* | 流水线 cron 任务执行的 Shell 命令。 |
| `CRON_QBTORRENT` | `str` | `'30 3 * * *'` | qBittorrent 上传器的 cron 调度（默认：凌晨 3:30）。 |
| `QBTORRENT_COMMAND` | `str` | *（见 .env.example）* | qBittorrent cron 任务执行的 Shell 命令。 |
| `CRON_PIKPAK` | `str` | `'0 5 * * *'` | PikPak 桥接的 cron 调度（默认：凌晨 5:00）。 |
| `PIKPAK_COMMAND` | `str` | *（见 .env.example）* | PikPak cron 任务执行的 Shell 命令。 |

#### Docker 任务开关

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `ENABLE_SPIDER` | `str` | `'true'` | 启用或禁用爬虫 cron 任务（`'true'` / `'false'`）。 |
| `ENABLE_PIPELINE` | `str` | `'true'` | 启用或禁用流水线 cron 任务。 |
| `ENABLE_QBTORRENT` | `str` | `'true'` | 启用或禁用 qBittorrent 上传器 cron 任务。 |
| `ENABLE_PIKPAK` | `str` | `'true'` | 启用或禁用 PikPak 桥接 cron 任务。 |

#### Docker 杂项

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `TZ` | `str` | *（无）* | 容器时区，例如 `Asia/Shanghai`、`America/New_York`。 |
| `MAX_LOG_SIZE` | `str` | *（无）* | 日志文件轮转前的最大大小，例如 `100M`。 |
| `MAX_LOG_FILES` | `int` | *（无）* | 保留的轮转日志文件最大数量。 |

### 16.2 Shell / CI 环境变量

在 Shell 或 GitHub Actions 工作流文件中设置，由各模块在运行时读取。

| 变量 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `STORAGE_BACKEND` | `str` | `'sqlite'` | 存储后端。`'sqlite'` —— 本地 SQLite 文件。`'d1'` —— Cloudflare D1（GitHub Actions）。`'dual'` —— 双写，从 D1 读取。 |
| `WRITE_MODE` | `str` | `'pending'` | 会话管理的写入模式。仅支持 `'pending'`；遗留 `'audit'` 请求会降级为 pending。 |
| `STRICT_DUAL_WRITE` | `str` | `''` | 设为 `'1'` 时，在 dual 模式下 D1 写入失败会导致运行失败。 |
| `COMMIT_SESSION_BULK` | `str` | 启用 | pending session commit 默认使用 bulk 路径。设为 `'0'`、`'false'`、`'no'`、`'off'` 或空值可回退到 per-href 路径。 |
| `D1_RECOVERY_OUTBOX_ENABLED` | `str` | `''` | ADR-010 Phase 2 开关。设为 `'1'` 时，安全 D1 写失败可进入 `reports/D1/d1_recovery_outbox.jsonl`；D1 模式仍会让写入失败，dual 模式会在 ordering key 清空前阻止提交。 |
| `D1_BATCHING_ENABLED` | `str` | `''` | 设为 `'1'` 可启用 ADR-010 Phase 3 safe-path micro-batching，仅作用于显式标记为 batch-safe 的操作。普通 SQL 仍同步执行。 |
| `D1_CIRCUIT_BREAKER_ENABLED` | `bool` | `true` | ADR-056 熔断器总开关（由 `_env_bool` 解析；接受 `1`/`true`/`yes`/`on`）。设为 `false` 可完全禁用按端点的熔断器。在熔断器构造时读取。 |
| `D1_BREAKER_TRIP_THRESHOLD` | `int` | `3` | 触发熔断器 OPEN 所需的连续瞬时 5xx 响应次数。 |
| `D1_BREAKER_PROBE_INTERVAL_SEC` | `float` | `5.0` | 熔断器 OPEN 期间 `SELECT 1` 健康检查探活的间隔秒数。 |
| `D1_BREAKER_MAX_OPEN_SEC` | `int` | `900` | 熔断器保持 OPEN 的最长秒数，超时后抛出 `D1CircuitOpenError`。recovery/cleanup 工作流通过 `D1_BREAKER_MAX_OPEN_SEC_RECOVERY` 将此值覆盖为 `120`。 |
| `D1_BREAKER_HALF_OPEN_SUCCESSES` | `int` | `1` | 关闭熔断器并恢复正常流量所需的成功探活次数。 |
| `D1_INTERNAL_ERROR_FLOOR_SEC` | `float` | `2.0` | D1 code-7500 内部错误内层重试退避的最小延迟（秒）。 |
| `D1_FLUSH_INTERVAL_MS` | `int` | `250` | 启用 D1 batching 后 safe batch 的最大等待窗口。 |
| `D1_STARTUP_REPLAY_ENABLED` | `str` | `''` | ADR-010 Phase 4 开关。设为 `'1'` 时，进程首次打开 D1 或 Dual 连接会清空非 dead-lettered 的恢复工作。 |
| `D1_STARTUP_REPLAY_MAX_ORDERING_KEYS` | `int` | `25` | 自动 startup replay 每次最多 drain 的 ordering key 数量。 |
| `D1_STARTUP_REPLAY_MAX_EVENTS_PER_KEY` | `int` | `100` | 自动 startup replay 对每个 ordering key 最多 replay 的事件数量。 |
| `LOG_LEVEL` | `str` | `'INFO'` | 当设为环境变量时，覆盖 `config.py` 中的 `LOG_LEVEL`。 |
| `LOG_STYLE` | `str` | `'compact'` | 日志输出格式。`'compact'` —— 简洁单行。`'plain'` —— 标准格式。`'verbose'` —— 完整四字段格式。 |
| `LOG_GITHUB_GROUPS` | `str` | `'auto'` | GitHub Actions 日志分组。`'on'` —— 始终输出 `::group::` 标记。`'off'` —— 从不。`'auto'` —— 自动检测 CI 环境。 |
| `VAR_MOVIE_SLEEP` | `str` | *（无）* | 覆盖休眠范围，格式为 `"min,max"`（秒）。见[休眠调优](#休眠调优)。 |

### 16.3 Docker 专用 `.env`（`docker/.env.example`）

`docker/.env.example` 文件提供了 Docker 容器的简化 cron 配置格式。使用与[Docker 定时任务调度](#docker-定时任务调度)中相同的变量，但采用替代的内联格式：

```bash
CRON_DAILY="0 8 * * * python3 pipeline.py --use-proxy"
```

这将调度和命令合并为一个变量。有关更多示例和流水线参数参考，请查看 `docker/.env.example` 中的注释。
