# 故障排查

JAVDB AutoSpider 的常见问题及解决方案。

## 目录

- [爬虫问题](#爬虫问题)
- [qBittorrent 问题](#qbittorrent-问题)
- [Git 问题](#git-问题)
- [代理问题](#代理问题)
- [JavDB 登录问题](#javdb-登录问题)
- [CloudFlare 绕过问题](#cloudflare-绕过问题)
- [下载指示器问题](#下载指示器问题)
- [调试模式](#调试模式)
- [GitHub Actions 特有问题](#github-actions-特有问题)
- [AI 运维诊断](#ai-运维诊断)

## 爬虫问题

**未找到条目 / "No movie list found"**
- 检查 javdb.com 是否可以从你的机器或代理访问（在浏览器中打开）。
- 如果使用代理，验证代理是否正在运行且可达。
- 对于自定义 URL 抓取（`--url`），确保你有有效的会话 cookie。运行 `python3 -m apps.cli.login` 刷新 cookie。
- 检查 CloudFlare 是否阻止了访问。如果配置了 CF 绕过服务，验证 CF 绕过服务是否正在运行。

**连接错误 / 超时**
- 验证网络连接。
- 检查 javdb.com 是否正在停机。
- 如果在企业防火墙后面，确保允许出站 HTTPS 流量。

**"The installed curl_cffi cannot impersonate ..."**
- 爬虫拒绝启动，因为已安装的 `curl_cffi` 版本太旧，无法模拟配置中的浏览器。没有这项检查，每个页面都会先在客户端内部失败一次并等待两遍，每页耗时超过正常的两倍。
- 在运行爬虫的环境里更新它：`pip install -r requirements.txt`。

**抓取比预期慢**
- 每个代理每工作 10 分钟以及每个阶段结束时，满 10 页就会记录一行 `Pace:`：页数、每页秒数（不含等待任务的时间）、当前惩罚倍率、协调器增加的秒数，以及按 HTTP 状态码或错误类型统计的首次尝试失败。
- 惩罚倍率高于 1.00 表示 JavDB 在最近 5 分钟内对该代理返回过 Cloudflare 质询、403、429 或 503，并且只有这个代理会变慢（查找 `HTTP ... from the site; slowing down`）。页面不存在（404）或连接错误不会让它变慢。
- 若首次尝试失败大多是同一种错误类型，说明是本地故障，而不是 JavDB 的问题。

**日志中出现 "Page not found (404)"**
- JavDB 上不存在该 URL 对应的页面。爬虫遇到第一个 404 就停止：不再尝试 bypass 或其他代理，也不会把失败记到任何代理头上。请检查 URL，而不是代理。

**未生成 CSV 文件**
- 检查 `reports/DailyReport/` 目录是否存在（该目录会自动创建，但如果在非常规环境中运行请验证）。
- 在 `--dry-run` 模式下，CSV 文件故意不写入。
- 查看爬虫日志（`logs/spider.log`）中运行期间的错误。

**CSV 只有表头行**
- 当所有索引条目都被过滤掉（已在历史记录中、已在 rclone 清单中，或被发行日期规则跳过）时属于预期行为。该次运行报告 `parsed 0`，不算失败。
- 爬虫始终会实际生成它向下游上报的那个 CSV，因此上传器会读到一个内容为空但格式合法的文件，并以"No torrent links found in CSV file"正常退出。

**爬虫失败并提示 "No magnet extracted from N detail pages"**
- 这次运行尝试了至少 10 个详情页（已解析 + 失败），却没有从任何页面提取到磁链。这通常说明 JavDB 改了页面结构，或详情页无法访问，而不是当天没有新内容，所以运行会以非零状态退出，而不是报告成功（BFR-051、BFR-052）。
- 若完全无法抓取或解析任何详情页（仅详情页遇到 Cloudflare 或登录墙，或 `div#magnets-content` 被移除），运行结果的 `failure_reason` 为 `detail_fetch_failed`；若页面能解析但没有磁链，则为 `zero_magnets_extracted`。
- 查看运行摘要中的失败影片列表，然后抓取一个详情页，把它的磁链列表结构与 `javdb/parsing/fallback/detail_parser.py` 和 Rust 解析器对照。

**爬虫失败并提示 "All N parsed detail pages lacked the tags / lead gender a content-filter rule needs"**
- 在至少 10 个已解析页面上，tag `include` / `regex_include` 或 `require_lead` 规则都读不到所需数据（`failure_reason` 为 `content_filter_data_missing`）。这些页面会被保留而不是丢弃，但详情页解析器很可能已经读不到 tag、演员或性别。
- 把一个详情页的 tag 与演员结构与解析器对照。规则过严、基于真实数据丢弃影片时不会触发此项。

**每日爬虫失败并提示 "Index guard: ..."**
- 每日运行会在抓取任何详情页、创建会话之前检查索引扫描结果，所以在这里失败不会暂存任何数据，重跑即可从头开始（BFR-052）。临时运行（`--url`）和 `--href-file` 运行只有在一个索引页都读不到时才会在这里失败（`index_pages_unread`），例如列表 URL 不存在（BFR-055）。其他检查和下面的警告不适用于它们。
- `index_pages_unread`：每日范围内有索引页在完整的代理 / CF 绕过回退之后仍无法读取（或代理池全部失效）。在 `--all` 下，只有其后还有可读页的不可读页才会使运行失败；扫描末尾的不可读页仍只是结束扫描。请在当天重跑 DailyIngestion，以免带「昨日」徽章的影片过期。
- `index_end_of_content`：某个每日页面看起来像列表末尾（空的 `movie-list`、`empty-message` 或 "No result"）。首页在扫描范围内不会结束，所以这是页面结构变化或拦截页。
- `index_page1_not_fresh`：第 1 页没有卡片，或者没有任何卡片带今日/昨日徽章（`今日新種` / `Today` 等）。第 1 页列出的是最新的磁链，所以这是徽章、标签或卡片结构变化，而不是当天没有新内容。
- `index_page1_magnet_labels_missing`：第 1 页的新种卡片中至少有 3 张、且至少四分之一没有任何已知磁链标签（`含磁鏈` / `DL` / `含中字磁鏈` / `CnSub DL` / `含LTX磁鏈` / `LTX DL`），最可能是标签改名或新增了标签。
- 对后两种情况，运行 `IndexProbe.yml`，从其 `tag_histogram` 中找出新标签，然后更新 `javdb/pipeline/index_selection.py` 中的标签集合。
- 第 1 页新种卡片不足一半时只会记录 `Index guard warning: ...`（同时出现在步骤摘要和邮件中），运行保持成功。

## qBittorrent 问题

**无法连接到 qBittorrent**
- 验证 qBittorrent 正在运行且 Web UI 已启用（**工具 > 首选项 > Web UI > 启用**）。
- 检查 config.py 中的 `QB_URL` 是否包含协议（`http://` 或 `https://`）和端口。
- 如果使用自签名证书的 HTTPS，在 config.py 中设置 `QB_VERIFY_TLS = False`。
- 测试连通性：`curl -k https://YOUR_QB_URL/api/v2/app/version`

**登录失败**
- 验证 config.py 中的 `QB_USERNAME` 和 `QB_PASSWORD`。
- 检查 qBittorrent 是否启用了基于 IP 的访问限制。
- 某些 qBittorrent 版本需要启用"对本地主机客户端绕过身份验证"选项。

**找不到 CSV 文件**
- 先运行爬虫生成 CSV 文件。
- 检查爬虫是否成功完成（退出码 0）。
- 验证上传器中的 CSV 路径是否与爬虫输出目录匹配。

## Git 问题

**身份验证失败**
- 使用个人访问令牌 (PAT) 代替密码。在 **GitHub > Settings > Developer settings > Personal access tokens** 中生成。
- 验证 config.py 中的 `GIT_USERNAME` 和 `GIT_PASSWORD`（即 PAT）。

**仓库未找到**
- 检查 `GIT_REPO_URL` 是否有拼写错误。
- 确保 PAT 对私有仓库具有 `repo` 权限范围。

**分支问题**
- 确保 `GIT_BRANCH` 与你仓库中的现有分支匹配。
- 对于新仓库，先创建分支或使用 `main`。

**并行运行在共享报告文件上发生冲突**
- 追加型报告文件（`reports/D1/*.jsonl`、按日期归档的 `reports/DailyReport/**` 与 `reports/AdHoc/**` CSV、`reports/pikpak_bridge_history.csv`）在 `.gitattributes` 中标记了 `merge=union`，自动提交时的 rebase 会自动保留两次运行各自追加的行。
- 整文件快照型报告（`reports/parsed_movies_history.csv`、`reports/rclone_inventory.csv`、`reports/dedup_history.csv`、`reports/D1/d1_port_summary.json`）被有意排除：冲突时推送步骤保留本次运行的版本（`git rebase -X theirs`）并发出列明相关文件的 workflow 警告——若并行运行后发现数据行缺失，请检查该运行的 annotations。

## 代理问题

**运行期间所有代理被封禁**
- 封禁状态是会话范围的（仅在内存中）。下次运行将从干净状态开始并重试所有代理。
- 查看爬虫日志中与封禁相关的消息。
- 考虑向代理池添加更多代理。
- 验证代理是否确实能访问 javdb.com：`curl -x http://proxy:port https://javdb.com`

**爬虫以退出码 2 退出**
- 退出码 2 表示在会话期间检测到代理被封禁。
- 如果封禁导致每日索引页无法读取，现在会更早失败，退出码为 1，并提示 `Index guard: index_pages_unread`（见爬虫问题）。
- 会话范围的冷却仅适用于该次运行。
- 添加更多代理或等待下次计划运行。

**冷却不按预期工作**
- 代理封禁是会话范围的（仅在内存中）。重启爬虫会重置所有封禁状态。
- 没有持久化的封禁文件或数据库表。

**封禁误报**
- 验证 javdb.com 是否确实可以从代理 IP 访问（通过代理在浏览器中测试）。
- 检查是否有看起来像封禁的 CloudFlare 验证。

**500 内部服务器错误 / 连接被拒绝**
- 检查代理服务器是否正在运行且可访问。
- 验证代理凭据（用户名/密码）。
- 如果密码包含特殊字符，请进行 URL 编码：
  ```python
  from urllib.parse import quote
  password = "My@Pass!"
  encoded = quote(password, safe='')
  # Output: My%40Pass%21
  ```
- 手动测试代理：`curl -x http://username:password@proxy:port https://javdb.com`

**代理密码中的特殊字符**

需要 URL 编码的常见字符：

| 字符 | 编码 |
|---|---|
| `@` | `%40` |
| `:` | `%3A`（仅在密码中，不包括 `@` 后面的分隔符） |
| `/` | `%2F` |
| `?` | `%3F` |
| `#` | `%23` |
| `&` | `%26` |
| `=` | `%3D` |
| `+` | `%2B` | 
| 空格 | `%20` |
| `!` | `%21` |

示例：`http://user:My@Pass!123@proxy:8080` 变为 `http://user:My%40Pass%21123@proxy:8080`

## JavDB 登录问题

**登录失败 -- 验证码错误**
- 验证码区分大小写。重试以获取新验证码。
- 考虑使用 GPT-4o Vision API（config.py 中的 `GPT_API_URL` / `GPT_API_KEY`）自动识别验证码。

**登录失败 -- 凭据无效**
- 验证 config.py 中的 `JAVDB_USERNAME` 和 `JAVDB_PASSWORD`。
- 先在浏览器中测试凭据。

**会话 cookie 不起作用**
- 验证运行登录脚本后 config.py 中的 cookie 已更新。
- 登录和爬虫运行使用相同的代理/网络。
- 尝试重新登录 -- cookie 通常在数天到数周后过期。

**何时需要重新登录：**
- 会话 cookie 已过期（通常在数天/数周后）
- 爬虫在有效的自定义 URL 上显示 "No movie list found"
- JavDB 返回年龄验证或登录错误
- 首次使用 `--url` 之前

有关详细的登录故障排查和手动 cookie 提取，请参阅 [JavDB 登录指南](../self-hoster/javdb-login.md)。

## CloudFlare 绕过问题

**连接 localhost:8000 被拒绝**
- 确保 CF 绕过服务正在运行。
- 检查端口 8000 是否可用：`netstat -an | grep 8000`
- 如果使用不同端口，更新 config.py 中的 `CF_BYPASS_SERVICE_PORT`。

**使用 CF 绕过时 "No movie list found"**
- 查看 CF 绕过服务日志中的错误。
- 确认该主机使用的是爬虫所用的协议方言 —— `GET /html?url=`
  （CloudflareBypassForScraping），而不是 `POST /v1`（FlareSolverr）。运行了错误
  服务的主机会返回 404，而这个失败只在 `DEBUG` 级别可见。
- 尝试重启 CF 绕过服务。

**代理 + CF 绕过不工作**
- CF 绕过服务必须与代理运行在同一台服务器上。
- 验证代理 IP 提取是否正确（查看爬虫日志）。
- 使用与你的拓扑相符的命令测试。端口是 `CF_BYPASS_SERVICE_PORT`，除非
  `CF_BYPASS_PORT_MAP` 为该 proxy 覆盖了端口 —— 拨错端口会把健康的部署误判为故障：

  ```bash
  # CF_BYPASS_VIA_PROXY=False —— 服务监听在 proxy 的公网 IP 上
  curl "http://proxy_ip:8000/html?url=https%3A%2F%2Fjavdb.com%2F"

  # CF_BYPASS_VIA_PROXY=True —— 服务仅绑定回环地址，
  # 需经由 proxy 隧道访问
  curl -x http://proxy_ip:7890 "http://127.0.0.1:8000/html?url=https%3A%2F%2Fjavdb.com%2F"
  ```

- 也可以让探测工具自行解析拓扑与端口：
  `python3 -m apps.cli.ops.cf_bypass_probe --proxy <name> --verbose`

**扫描整个绕过层**

运行探测工具，按 proxy 查看 JavDB 是否被墙、以及每个绕过服务实际返回了什么：

```bash
python3 -m apps.cli.ops.cf_bypass_probe
```

也可以在 Actions 页面手动触发 `CFBypassProbe.yml`。参见
[CLI 参考手册](../developer/cli-reference.md#cf-bypass-probe-cli)。

**日志中出现 "Site-wide Cloudflare challenge detected"**

JavDB 正在对每个出口 IP 都返回验证页。不会因此向 coordinator 上报任何 proxy，因此
无论如何配置，代理池都保持完好。

该 run 还会切换为绕过优先 —— 但仅在 `CF_BYPASS_ENABLED` 为真时才真正生效。若绕过层
被关闭，这条日志照样会出现，而所有请求仍然走直连路径，因此在这堵墙撤下之前，受验证
保护的页面会持续失败。第一次成功的直连抓取后就会恢复为直连优先。参见
[CloudFlare 绕过](../self-hoster/cloudflare-bypass.md#绕过优先的顺序)。

## 下载指示器问题

**指示器未添加**
- 检查历史文件（`reports/parsed_movies_history.csv`）是否存在且格式正确。
- 历史数据库（`reports/history.db`）是主要来源；CSV 是旧版后备方案。

**上传器跳过了太多种子**
- 检查历史文件是否包含应清理的过时记录。
- 使用 `--ignore-history` 为单次运行绕过历史检查。

**历史格式问题**
- 系统会自动迁移旧格式。如果问题持续，运行：
  ```bash
  python3 javdb/migrations/tools/update_history_format.py
  ```
- 有关所有可用迁移工具，请参阅 [migration-scripts.md](migration-scripts.md)。

## 调试模式

要查看详细操作，提高日志级别。环境变量的优先级高于 config.py：

```bash
# 启用调试日志
export LOG_LEVEL=DEBUG

# 可选：在排查日志格式问题时强制控制台使用旧版 4 字段格式
export LOG_STYLE=verbose

# 可选：从 CI 提取原始日志时关闭 ::group:: 折叠
export LOG_GITHUB_GROUPS=off
```

或在 config.py 中设置：

```python
LOG_LEVEL = 'DEBUG'
```

### DEBUG 级别揭示的信息

- **代理池详情**：每个代理的成功率、最近成功时间、最近失败时间戳（在 `INFO` 级别下仅显示单行摘要 `available=N/total / cooldown=K / banned=B`）
- **Rust 扩展日志**：Rust 端日志目标（`javdb_rust_core::proxy::pool` 等）通过 `pyo3_log` 流经 Python 格式化器，以简短显示名称呈现：`ProxyPool`、`BanManager`、`FetchEngine`、`Parser`
- **数据库操作**：详细的 SQL 查询和行数
- **HTTP 请求**：完整的请求/响应详情，用于调试连通性

## GitHub Actions 特有问题

**ARTIFACT_KEY 未配置**
- 每个 job 都对缺少的 `ARTIFACT_KEY` secret 进行守卫。在 **Settings > Secrets and variables > Actions > Secrets** 下添加它。

**Cron 未触发**
- 对于 60 天没有提交活动的仓库，GitHub 会禁用计划工作流。推送一次提交或手动触发运行。

**CI 中邮件未发送**
- 检查 `SMTP_*` secrets 是否已配置。
- Gmail 需要使用应用专用密码，而非常规登录密码。
- 当 SMTP 发送失败时，邮件 job 以退出码 2 退出（因此 CI 不会静默地标记为"已通知"）。

**Rollback 失败**
- 查看 rollback 日志 artifact（保留 14 天）。
- 手动 rollback：**Actions > RollbackD1 > Run workflow** 并填入 session ID。
- 有关完整 SOP 和调度矩阵，请参阅 [d1-rollback.md](d1-rollback.md)。

## AI 运维诊断

ADR-026 新增了一个只读诊断助手，用于失败的 ingestion run 和 D1 运维事件。它会收集紧凑的 evidence bundle，运行确定性 detectors，可选使用 AI 综合层，持久化一条 `OpsIncidents` 记录，并输出结构化摘要。

手动运行：

```bash
python3 -m apps.cli.ops.diagnose_run \
  --run-id 123456789 \
  --attempt 1 \
  --session-id 20260527T120000.000000Z-abcd-0001 \
  --workflow-name DailyIngestion \
  --workflow-result failure \
  --json
```

该助手只提供建议。它不会 rollback session、重跑 workflow、修改 D1，或删除 qBittorrent 任务。

### Incident 历史与相似事件

diagnostics API 会通过下面的接口暴露已持久化 incident：

```bash
curl -H "Authorization: Bearer <token>" \
  "<api>/api/diag/ops-incidents?status=open&incident_type=failed_ingestion"
```

Web UI 会在 **诊断 -> Ops Incidents** 展示同样的只读记录。相似 incident 基于确定性 feature overlap：incident type、confidence、trigger source、text tokens、unsafe action tokens 和 evidence kinds。Phase 2 的 score 是可解释的，不使用 embedding。

这个页面只用于调查。它不能 rollback、rerun、delete、apply drift fix，也不能把 recovery work 标记为 resolved。

### 门控式修复建议

ADR-026 Phase 3 可以给 incident 附加 remediation proposal。proposal 是可审计的建议，不是已经执行的任务。系统可以展示 runbook 链接或 command preview，但 operator 仍必须手动执行底层 rollback、rerun、drift apply、qB inspection 或 recovery 命令。

Proposal 状态：

- `proposed` - 由确定性 policy 生成。
- `approved` - admin 复核后接受该建议。
- `rejected` - admin 拒绝该建议。
- `expired` - 对当前 incident 状态已经不再有效。

Safety level：

- `safe_to_prepare` - 可以安全展示为下一步只读操作。
- `requires_review` - 使用 command preview 前必须复核 required checks。
- `blocked` - blocked reasons 解决前不能执行。

### 主动 incident 告警

ADR-026 Phase 4 可以在检测到 incident 时主动告警 operator。incident 持久化到 D1 之后，一个确定性 policy 决定是否告警。投递本身由现有的 ADR-039 notify dispatch 负责；这一层只决定是否触发并记录结果。它不执行 remediation。

Alert policy 由 operator 按 incident type 调整：

- `enabled` - 该 incident type 是否告警。
- `min_confidence` - 仅当诊断 confidence 至少达到该级别时才告警（`low` < `medium` < `high`）。
- `channels` - 该 policy 允许使用的 ADR-039 backend 名称。为空表示使用 ADR-039 常规 active backend 列表；非空时通过 ADR-039 现有 backend 选择逻辑过滤投递目标。

Alert event 状态：

- `fired` - 存在匹配且启用的 policy、confidence 达到阈值，且当前进程已取得 incident 级告警 claim；随后投递交给 ADR-039。
- `suppressed` - 该 incident 此前已经告警过（按 `incident_id` 去重）。
- `skipped` - 没有匹配且启用的 policy、incident confidence 低于 policy 阈值，或 policy channel 与 active ADR-039 notify backend 没有交集（`no_delivery`）。

告警是 opt-in 且尽力而为：投递失败会记录日志但不会让诊断崩溃，alert event 仍会被记录以供审计。
