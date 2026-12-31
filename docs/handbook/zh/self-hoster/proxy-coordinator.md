# Proxy Coordinator —— 从零开始的部署手册

> 面向运维的 step-by-step 指南。把 Cloudflare Worker + Durable Object
> 部署到 Cloudflare 免费层，并把 GitHub Actions 的 5 个 workflow 接入
> 跨实例的 per-proxy 节流协调。**全程零成本，可随时无代价回滚。**

> **Worker 源码仓库**：
> [TongWu/JAVDB_AutoSpider_Proxycoordinator](https://github.com/TongWu/JAVDB_AutoSpider_Proxycoordinator)
>
> Worker / Durable Object 的 TypeScript 源码、`wrangler.toml`、单测、
> 配额脚本都已经从本 monorepo 拆到上述独立 repo 中（拆分原因：部署生命
> 周期、依赖工具链 (Node + wrangler) 与 Python spider 完全独立）。
> 本文中所有 `cd JAVDB_AutoSpider_Proxycoordinator` 步骤都假设你已经
> `git clone` 了那个仓库到本地任意目录。Python 客户端
> ([`javdb/proxy/coordinator/proxy_coordinator_client.py`](../../../../javdb/proxy/coordinator/proxy_coordinator_client.py))
> 仍然在本仓库内，这两边通过 HTTP + token 解耦。

---

## 目录

- [0. 这是什么 / 为什么需要](#0-这是什么--为什么需要)
- [1. 前置准备（一次性）](#1-前置准备一次性)
  - [1.1 Cloudflare 账号](#11-cloudflare-账号)
  - [1.2 本地工具](#12-本地工具)
  - [1.3 克隆 Worker 仓库 + 一次性 OAuth 登录](#13-克隆-worker-仓库--一次性-oauth-登录)
- [2. 项目目录速览](#2-项目目录速览)
- [3. 本地开发与单测](#3-本地开发与单测)
- [4. 生成与配置 token](#4-生成与配置-token)
- [5. 首次部署](#5-首次部署)
- [6. GitHub Actions 接入](#6-github-actions-接入)
  - [6.1 添加 GitHub Secret 与 Variable](#61-添加-github-secret-与-variable)
  - [6.2 触发一次手动 AdHocIngestion 验证](#62-触发一次手动-adhocingestion-验证)
- [7. 监控与可观测性](#7-监控与可观测性)
  - [7.1 Cloudflare Dashboard](#71-cloudflare-dashboard)
  - [7.2 Workers Analytics Engine 查询](#72-workers-analytics-engine-查询)
  - [7.3 70 k req/天 告警阈值（运维约定）](#73-70-k-req天-告警阈值运维约定)
- [8. 回滚步骤](#8-回滚步骤)
  - [8.1 软关闭（保留 Worker，但 Python 走本地节流）](#81-软关闭保留-workerpython-走本地节流)
  - [8.2 完全拆除](#82-完全拆除)
- [9. proxy_id 一致性（CRITICAL）](#9-proxy_id-一致性critical)
- [10. 免费额度核算](#10-免费额度核算)
- [11. 故障排查 FAQ](#11-故障排查-faq)
  - [Q1. `401 Unauthorized`](#q1-401-unauthorized)
  - [Q2. `400 missing proxy_id`](#q2-400-missing-proxy_id)
  - [Q3. `429 Too Many Requests` 或日累计 100 k 触顶](#q3-429-too-many-requests-或日累计-100-k-触顶)
  - [Q4. `wait_ms` 异常长（>30 s）](#q4-wait_ms-异常长30-s)
  - [Q5. 多个 runner 跑着跑着，只有一个的吞吐高](#q5-多个-runner-跑着跑着只有一个的吞吐高)
  - [Q6. 部署后 spider 完全不调用 coordinator](#q6-部署后-spider-完全不调用-coordinator)
  - [Q7. DO 数量过多](#q7-do-数量过多)
- [12. 升级 / 进阶](#12-升级--进阶)
- [13. Cross-runtime login state DO（GlobalLoginState）](#13-cross-runtime-login-state-dogloballoginstate)
  - [13.1 工作流程（Python 端）](#131-工作流程python-端)
  - [13.2 端点速查](#132-端点速查)
  - [13.3 部署（与 §5 同步）](#133-部署与-5-同步)
  - [13.4 Python 端配置](#134-python-端配置)
  - [13.5 故障排查](#135-故障排查)
  - [13.6 回滚](#136-回滚)
- [14. P1-A：跨 run proxy ban + CF bypass 共享（搭车 ProxyCoordinator）](#14-p1-a跨-run-proxy-ban--cf-bypass-共享搭车-proxycoordinator)
  - [14.1 协议改动（向后兼容）](#141-协议改动向后兼容)
  - [14.2 默认 TTL（`wrangler.toml [vars]`）](#142-默认-ttlwranglertoml-vars)
  - [14.2.1 CF 自动封禁 (ADR-043)](#1421-cf-自动封禁-adr-043)
  - [14.3 运维 cheat sheet](#143-运维-cheat-sheet)
  - [14.4 回滚](#144-回滚)
- [15. P1-B / P2-A：MovieClaim DO（跨 runner detail 互斥 + 失败冷却）](#15-p1-b--p2-amovieclaim-do跨-runner-detail-互斥--失败冷却)
  - [15.1 解决的问题](#151-解决的问题)
  - [15.2 协议端点](#152-协议端点)
  - [15.3 部署（与 §5 同步）](#153-部署与-5-同步)
  - [15.4 默认 `auto`：`MOVIE_CLAIM_ENABLED` 三态语义](#154-默认-automovie_claim_enabled-三态语义)
  - [15.5 跨日 ingestion 注意](#155-跨日-ingestion-注意)
  - [15.6 故障排查](#156-故障排查)
  - [15.7 回滚](#157-回滚)
- [16. P2-E：RunnerRegistry（运维可观测 + 配置漂移检测）](#16-p2-erunnerregistry运维可观测--配置漂移检测)
  - [16.1 解决的问题](#161-解决的问题)
  - [16.2 协议端点](#162-协议端点)
  - [16.3 配置漂移告警](#163-配置漂移告警)
  - [16.4 部署](#164-部署)
  - [16.5 故障排查](#165-故障排查)
  - [16.6 回滚](#166-回滚)
- [17. P2-C：登录配额跨 runner 冷却](#17-p2-c登录配额跨-runner-冷却)
  - [17.1 解决的问题](#171-解决的问题)
  - [17.2 协议改动（向后兼容）](#172-协议改动向后兼容)
  - [17.3 默认配置（`wrangler.toml [vars]`）](#173-默认配置wranglertoml-vars)
  - [17.4 故障排查](#174-故障排查)
  - [17.5 回滚](#175-回滚)
- [18. P2-D：代理池跨 run 健康度评分](#18-p2-d代理池跨-run-健康度评分)
  - [18.1 解决的问题](#181-解决的问题)
  - [18.2 协议改动（向后兼容）](#182-协议改动向后兼容)
  - [18.3 客户端集成](#183-客户端集成)
  - [18.4 调参建议](#184-调参建议)
  - [18.5 回滚](#185-回滚)
- [19. Post-deploy 烟雾测试脚本](#19-post-deploy-烟雾测试脚本)
- [20. W2：多 Runner 加固（运维说明）](#20-w2多-runner-加固运维说明)
  - [20.1 MovieClaim Href 子分片（W2.2）](#201-movieclaim-href-子分片w22)
  - [20.2 Coordinator 降级熔断器（W2.3 + W2.1）](#202-coordinator-降级熔断器w23--w21)
  - [20.3 DO Alarm 批量限制（W2.4）](#203-do-alarm-批量限制w24)
  - [20.4 常数时间 Token 比较（W2.5）](#204-常数时间-token-比较w25)
  - [20.5 RunnerRegistry Prune 持久化（W2.6）](#205-runnerregistry-prune-持久化w26)
  - [20.6 Stage 时间戳保留（W2.7）](#206-stage-时间戳保留w27)
  - [20.7 心跳 Runner 数量（W2.1）](#207-心跳-runner-数量w21)
- [22. 代理名册（ADR-065）](#22-代理名册adr-065)

---

## 0. 这是什么 / 为什么需要

当前每个 GH Actions runner 进程内部，每个 worker 都有自己的拟人化
sleep + 三窗口节流（`javdb/spider/runtime/sleep.py`）。
但这是**进程本地的**：当两个 GH Actions 运行同时跑（共用同一份
`PROXY_POOL_JSON`），它们会互不知情地通过同一个物理代理同时发请求，
打破了拟人化间隔。

本方案为每个 `proxy_id` 创建一个 Cloudflare Durable Object 实例。DO
按 id 串行化执行，天然适合做 per-proxy 互斥锁 + 共享 throttle 状态。
每次 spider 发请求前先 `POST /lease`，DO 返回必须等待的 `wait_ms`，
spider 等够后才发请求。任意 runner 命中 CF Turnstile 时通过 `/report`
通知 DO，所有其它 runner 在下次 lease 时都会拿到提升的 `penalty_factor`。

**Fail-open 设计**：Worker 不可达 / token 错配 / 网络故障时，Python 端
自动退回到原来的本地节流路径，不影响业务。

---

## 1. 前置准备（一次性）

### 1.1 Cloudflare 账号

- 访问 <https://dash.cloudflare.com/sign-up> 注册
- Free Plan 即可，**无需绑定信用卡**
- 记下右下角的 **Account ID**（`Workers & Pages` 页面也能看到）

### 1.2 本地工具

```bash
# Node.js >= 20（macOS 上 brew 安装最简单）
brew install node

# 验证
node --version   # 应 >= 20
npm --version
```

### 1.3 克隆 Worker 仓库 + 一次性 OAuth 登录

```bash
# 任选一个本地目录（与本 spider repo 平级最方便）
git clone https://github.com/TongWu/JAVDB_AutoSpider_Proxycoordinator.git
cd JAVDB_AutoSpider_Proxycoordinator
npm install              # 安装 wrangler 等依赖
npx wrangler login       # 弹出浏览器，点 Allow
```

成功标志：终端显示 `Successfully logged in.`

---

## 2. 项目目录速览

```text
JAVDB_AutoSpider_Proxycoordinator/   # 独立 GitHub repo（已 git clone）
├── wrangler.toml                    # Worker + DO 绑定 + 可调常量
├── package.json
├── tsconfig.json
├── vitest.config.ts
├── src/
│   ├── index.ts                     # Worker 入口（路由、认证）
│   ├── proxy_coordinator.ts         # ProxyCoordinator DO 实现
│   └── types.ts                     # Env / 请求类型
├── test/
│   └── proxy_coordinator.test.ts    # vitest-pool-workers 单测（15 个）
└── scripts/
    └── check-quota.sh               # 日 lease 数告警脚本
```

`wrangler.toml` 里 `[[migrations]] new_sqlite_classes = ["ProxyCoordinator"]`
表示**只用 SQLite-backed DO**，因为 Free Plan 只支持 SQLite-backed。

---

## 3. 本地开发与单测

```bash
cd JAVDB_AutoSpider_Proxycoordinator
npm install
npx wrangler dev                       # http://localhost:8787 开发服务器
```

另开一个终端跑烟囱测试：

```bash
TOKEN=devtoken
curl -s -X POST http://localhost:8787/lease \
  -H "Authorization: Bearer $TOKEN" \
  -H "content-type: application/json" \
  -d '{"proxy_id": "test", "intended_sleep_ms": 1000}'
# 期望: {"wait_ms": 1XXX, "penalty_factor": 1.0, ...}
```

> **注意**：本地开发模式 token 可以是任何字符串，但生产部署一定要用
> `wrangler secret put` 设置真正的强随机 token。

跑全部单测：

```bash
npx vitest run     # 应输出 "15 passed"
npx tsc --noEmit   # 类型检查
```

---

## 4. 生成与配置 token

```bash
# 生成 64 字符强随机 hex
TOKEN=$(openssl rand -hex 32)
echo "Save this token: $TOKEN"      # 一定要保存！会同时设到 GH Secrets

# 部署到 Cloudflare 作为 Worker secret
echo -n "$TOKEN" | npx wrangler secret put PROXY_COORDINATOR_TOKEN
# 提示 "✨ Success!" 即成功
```

**Token 用途**：Worker 的 `/lease` `/report` `/state` 端点都要求
`Authorization: Bearer <TOKEN>` header；Python 端会自动加。`/health`
不需要 token，方便监控探活。启动时 Python 客户端最多探测 `/health` 3 次
（退避 1 s、2 s）才判定 Worker 不可用，因此单次探测丢包不会让
`STORAGE_BACKEND=d1` 的运行失败。

---

## 5. 首次部署

```bash
cd JAVDB_AutoSpider_Proxycoordinator
npx wrangler deploy
```

输出形如：

```text
Total Upload: 6.71 KiB / gzip: 2.34 KiB
Uploaded proxy-coordinator (3.21 sec)
Published proxy-coordinator (1.42 sec)
  https://proxy-coordinator.<your-subdomain>.workers.dev
```

**记下这个 URL**，下一步要写入 GitHub。

验证存活：

```bash
curl https://proxy-coordinator.<your-subdomain>.workers.dev/health
# 应返回: ok
```

带 token 的实际验证：

```bash
TOKEN=<上一步的 token>
curl -X POST https://proxy-coordinator.wuengineer.workers.dev/lease \
  -H "Authorization: Bearer $TOKEN" \
  -H "content-type: application/json" \
  -d '{"proxy_id": "smoke-test", "intended_sleep_ms": 500}'
# 应返回 JSON: {"wait_ms": ~500, "penalty_factor": 1.0, ...}
```

---

## 6. GitHub Actions 接入

### 6.1 添加 GitHub Secret 与 Variable

打开你的仓库 → **Settings** → **Secrets and variables** → **Actions**：

- **Secrets** 标签页 → **New repository secret**：
  - Name: `PROXY_COORDINATOR_TOKEN`
  - Value: 第 4 步生成的 token

- **Variables** 标签页 → **New repository variable**：
  - Name: `PROXY_COORDINATOR_URL`
  - Value: 第 5 步部署的 URL（不要带尾斜杠）

> 因为这些 workflow 都用了 `environment: Production`，请在
> Production environment 里添加，而不是 Repository 级别（如果两者
> 都有，environment 优先）。

### 6.2 触发一次手动 AdHocIngestion 验证

在 GitHub UI：**Actions** → 选 `JavDB Ad Hoc Ingestion` → **Run workflow**

预期日志变化（在 `Step 1 - Run Spider` 步骤里）：

```text
INFO:SpiderState: Proxy coordinator client initialised: base_url=https://proxy-coordinator.acme.workers.dev
DEBUG:SleepMgr: Coordinator lease: wait=8.42s (local=7.30s, reason=ok, remote_penalty=1.00, proxy=JP-1)
```

如果反而看到：

```text
INFO:SpiderState: Proxy coordinator not configured (PROXY_COORDINATOR_URL/TOKEN unset) — using local throttling only
```

那就是 GH 变量没注入到 worker — 检查第 6.1 步的环境层级是否正确。

---

## 7. 监控与可观测性

### 7.1 Cloudflare Dashboard

**Workers & Pages** → `proxy-coordinator` → **Metrics** 标签：
- 请求总数（CPU 时间、错误率）
- 实时调用日志（点 **Logs** 标签开启 Tail）

### 7.2 Workers Analytics Engine 查询

每次 `/lease` / `/report` 都写一行到 `proxy_coordinator_leases` 数据集。
通过 SQL API 查询：

```bash
ACCOUNT_ID=<your account id>
TOKEN=<API token with "Account Analytics: Read" perm>

curl -X POST "https://api.cloudflare.com/client/v4/accounts/${ACCOUNT_ID}/analytics_engine/sql" \
  -H "Authorization: Bearer ${TOKEN}" \
  --data-binary @- <<'SQL'
SELECT toDate(timestamp) AS day, COUNT(*) AS leases
FROM proxy_coordinator_leases
WHERE blob1 = 'lease'
GROUP BY day
ORDER BY day DESC
LIMIT 7
FORMAT JSON
SQL
```

或用脚本：

```bash
export CLOUDFLARE_ACCOUNT_ID=...
export CLOUDFLARE_API_TOKEN=...
bash JAVDB_AutoSpider_Proxycoordinator/scripts/check-quota.sh
# 输出: Last-24h lease count: 4823 (threshold: 70000)
```

### 7.3 70 k req/天 告警阈值（运维约定）

Free Plan 的硬性上限是 100,000 Worker requests/天 + 100,000 DO
requests/天。**约定**：当 24 小时滚动 lease 数超过 **70,000**（70%）
时立即处理（提频降页范围 / 升级到 Paid Plan $5/月）。

可选：把 `scripts/check-quota.sh` 设成日 cron（GitHub Actions 也行）：

```yaml
# .github/workflows/CoordinatorQuotaCheck.yml （可选 — 未默认提交）
on:
  schedule:
    - cron: '0 */6 * * *'   # 每 6 小时一次
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout coordinator repo
        uses: actions/checkout@v6
        with:
          repository: TongWu/JAVDB_AutoSpider_Proxycoordinator
      - run: bash scripts/check-quota.sh
        env:
          CLOUDFLARE_ACCOUNT_ID: ${{ secrets.CLOUDFLARE_ACCOUNT_ID }}
          CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}
```

---

## 8. 回滚步骤

### 8.1 软关闭（保留 Worker，但 Python 走本地节流）

GitHub → Settings → Variables → 删除 `PROXY_COORDINATOR_URL`（或清空它）

下一次 spider 运行启动时会输出：

```text
Proxy coordinator not configured (PROXY_COORDINATOR_URL/TOKEN unset) — using local throttling only
```

行为退回到 PR 之前。**零代码改动**。

### 8.2 完全拆除

```bash
cd JAVDB_AutoSpider_Proxycoordinator
npx wrangler delete
```

DO 实例和 SQLite 状态会一并删除。可以随时重新 `wrangler deploy` 重建。

---

## 9. proxy_id 一致性（CRITICAL）

DO 通过 `idFromName(proxy_id)` 寻址，**所有 runner 必须用同一字符串**，
否则同一物理代理会被路由到不同 DO 实例，互斥彻底失效（且**无报错**）。

Python 客户端的归一化规则（见
[`javdb/proxy/coordinator/proxy_coordinator_client.py`](../../../../javdb/proxy/coordinator/proxy_coordinator_client.py)
的 `_normalize_proxy_id()`）：

1. 优先用 `PROXY_POOL_JSON` 里的 `name` 字段（去掉首尾空格，截到 256 字符）
2. 没有 `name` 时 fallback 到 `proxy-<sha1(host:port)[:16]>`

**强烈建议运维所有代理都显式设置 `name`，并保证多个 runner 看到的
`PROXY_POOL_JSON` 字符串完全一致**。

```jsonc
// PROXY_POOL_JSON Secret（推荐格式）
[
  {"name": "JP-1", "http": "http://user:pass@1.2.3.4:8080"},
  {"name": "JP-2", "http": "http://user:pass@5.6.7.8:8080"}
]
```

如果某代理缺少 `name`，`PROXY_POOL_JSON` 没有提供该项，Python 端会从
`host:port` 派生一个稳定的 `proxy_id` 并打一条 **WARNING** 日志（不会
抛错，pipeline 不中断）：

```text
Coordinator proxy_id derived from host:port hash: proxy-<16hex> — recommend setting `name` in PROXY_POOL_JSON so all runners agree
```

---

## 10. 免费额度核算

| 资源 | Free Plan 上限 | 中位场景占用 | 上沿场景占用 |
|---|---|---|---|
| Worker requests | 100,000/天 | 5,000 (5%) | 20,000 (20%) |
| DO requests | 100,000/天 | 5,000 (5%) | 20,000 (20%) |
| DO Duration | 13,000 GB-s/天 | ~5 GB-s (0.04%) | ~30 GB-s (0.23%) |
| DO SQLite rows R/W | 5 M / 100 K /天 | 5,000 (5%) | 20,000 (20%) |
| DO Storage | 5 GB | <1 MB | <1 MB |

数据来源：<https://developers.cloudflare.com/durable-objects/platform/pricing/>

中位 = `DailyIngestion` 1 次/天，约 5,000 次 JavDB HTTP；上沿 = 触发了较多
CF 重试链。**实例数（M 个 GH Actions 同时跑）不影响总请求数**，因为
DO 的 `next_available_at` + 三窗口把每代理总吞吐限死在拟人化节流的
上限内。所以增加并发实例只是把同一份吞吐切分给更多 runner 共享。

> **W2 子分片说明**：`NUM_CLAIM_SHARDS=4`（默认）下，扇出操作
> （`/commit_completed_movies`、`/rollback_staged_movies`、
> `/sweep_orphan_stages`）每次发送 5 个 DO 子请求（4 个子分片 + 1 个遗留分片）。
> 每次运行约 3 次 session 级操作，增加约 15 个 DO 请求——相对于每部电影的 claim
> 调用可以忽略不计。

---

## 11. 故障排查 FAQ

### Q1. `401 Unauthorized`
- GH Secret 与 Worker Secret 不一致 → 重新跑第 4 步同步两端

### Q2. `400 missing proxy_id`
- Python 客户端没传 `proxy_id`，通常是 spider 端 wiring bug
- 检查 `state.global_proxy_coordinator` 是否成功初始化（看 INFO 日志）

### Q3. `429 Too Many Requests` 或日累计 100 k 触顶
- 升级到 Workers Paid Plan（$5/月，提供 10M req/月）
- 或临时降低单次 ingestion 量级。自 [ADR-057](../../../design/ADR-057-Dynamic-Daily-Index-Pagination/ADR-057-dynamic-daily-index-pagination.zh.md) 起，`PAGE_END` 只是扫描**下限**——只要页面还带今日/昨日徽章，每日扫描就会继续向后延伸，因此在放种多的日子里单独调低它并不能限流。要恢复 `PAGE_END` 的硬上限语义，设 `PAGE_SCAN_DYNAMIC=False`；要保留动态扫描但限制延伸幅度，调低 `PAGE_SCAN_MAX`

### Q4. `wait_ms` 异常长（>30 s）
1. 检查 DO 状态 dump：
   ```bash
   curl -H "Authorization: Bearer $TOKEN" \
     "https://proxy-coordinator.../state?proxy_id=JP-1"
   ```
2. 看 `requestTimestamps` 长度是否接近 110（30 分钟窗口上限）—
   说明这个代理被多个 runner 同时高频使用，是预期行为
3. 如果 `cfEvents` 不为 0，说明 CF 事件提升了 penalty

### Q5. 多个 runner 跑着跑着，只有一个的吞吐高
- 99% 是 `proxy_id` 不一致（见 §9）
- 看 Analytics Engine 数据：
  ```sql
  SELECT blob1 AS op, blob0 AS proxy_id, COUNT(*) AS n
  FROM proxy_coordinator_leases
  WHERE timestamp > NOW() - INTERVAL '1' HOUR
  GROUP BY blob0, blob1 ORDER BY n DESC
  ```
  如果同一物理代理出现两个不同的 `proxy_id`，就是 name 字段不一致

### Q6. 部署后 spider 完全不调用 coordinator
- `Proxy coordinator not configured` 日志：GH Var/Secret 没注入。检查：
  - 名字大小写是否完全是 `PROXY_COORDINATOR_URL` / `PROXY_COORDINATOR_TOKEN`
  - 是否设到了 `Production` environment（workflow 里 `environment: Production`）
  - 在 workflow 的 `Generate config.py from GitHub Variables and Secrets` step 里是否能看到对应的 `VAR_PROXY_COORDINATOR_URL` env

### Q7. DO 数量过多
- 上限是 50 万 DO instances/账号，按代理计应远低于此
- 单个 DO storage 上限是 10 GB（远超我们的几百字节状态）

---

## 12. 升级 / 进阶

- **多区域**：Cloudflare DO 自动选最近的 PoP，无需配置
- **自定义域名**：在 Cloudflare DNS 加 CNAME → Worker route，省掉
  `<subdomain>.workers.dev` 长尾巴
- **更细的 throttle 调优**：编辑 `wrangler.toml` 的 `[vars]` 节，重新
  `wrangler deploy`，无需改 Python 端
- **新增端点**：在 `src/index.ts` 加路由，`src/proxy_coordinator.ts`
  加 DO 方法

---

## 13. Cross-runtime login state DO（GlobalLoginState）

第 0–12 节描述的 `ProxyCoordinator`（per-proxy 节流 DO）解决了**请求节奏**
跨 runner 的协调问题。但 JavDB 还有第二个跨 runner 隐患——**at-most-one
登录会话**：在代理 A 上登录会让代理 B 此前持有的 cookie 失效。如果 N 个
GH Actions 同时跑，每个 runner 都各自 attempt_login_refresh，会出现：

1. 重复登录浪费 GPT 验证码 / 账号 lockout 风险升高；
2. 后登录的 runner 抢占 cookie → 其它 runner 全部 cookie 失效 → 重新登录
   → 死循环。

`GlobalLoginState` 是部署在**同一个 Worker** 内的**第二个 DO 类**（singleton
`idFromName("global")`），存储 `(logged_in_proxy_name, encrypted_cookie,
version, last_verified_at)` 加一个 `lease` 互斥锁。同一个
`PROXY_COORDINATOR_TOKEN` 同时承担：
- 5 个 `/login_state*` 端点的 Bearer 鉴权；
- AES-GCM 256 加密 cookie 的密钥推导（HKDF-SHA256）。

### 13.1 工作流程（Python 端）

启动时 `_inherit_login_state` 先 `GET /login_state` 拿一份现成的 cookie；
没有 cookie 时按需走 `acquire_lease` → 实际登录 → `publish` →
`release_lease`。被另一 runner 抢锁的 worker 不会阻塞——LoginCoordinator
把 `LoginRequired` 的 task 投到本地 `_pending_login_tasks` deque，由
`_poll_login_state_loop` daemon 每 3s 轮询 DO；一旦观察到 `version`
增长就把新 cookie 注入对应 worker 并重新分发 parked task。如果 lease
已空闲且没有发布新的 `version`（持锁方登录失败），或在一个 lease TTL
（60s，例如持锁方崩溃）内都没有新的 `version`，parked task 会重新走正常
登录流程：本 runner 自己登录、再次排在存活的对端之后等待，或在自身登录
预算内失败，而不是无限等待。**期间其它代理的 worker 完全不受影响**，正常
拉非登录页面。

### 13.2 端点速查

> 完整 schema 与示例 curl 见 Worker repo README 的 "GlobalLoginState
> endpoints" 一节。

| 端点 | 用途 |
|---|---|
| `GET /login_state` | 读当前 (proxy_name, 解密 cookie, version) |
| `POST /login_state/acquire_lease` | 获取 5–300s 的再登录互斥锁 |
| `POST /login_state/publish` | 持锁者发布新 cookie（version+1） |
| `POST /login_state/invalidate` | 乐观锁标记 cookie 失效 |
| `POST /login_state/release_lease` | 持锁者释放互斥锁 |
| `POST /login_state/record_attempt` | 追加一次 success/failure 记录；失败带 `reason:"cf_challenge"` 会把该代理标为登录封锁（ADR-063） |
| `POST /login_state/report_all_blocked` | 爬虫报告所有代理都被封锁；每个封锁时段只有第一次返回 `first:true`（ADR-063） |

`GET /login_state` 还会返回 `last_success_proxy`（`invalidate` 不会清除它）和
`login_blocked`（代理名到 `blocked_until`）。封锁 TTL 是 `wrangler.toml` 里的
`LOGIN_PROXY_BLOCK_TTL_SEC`（默认 86400，最多 30 天）。

### 13.3 部署（与 §5 同步）

`wrangler deploy` 时新增的 `[[migrations]] tag = "v2"` 会自动创建
`GlobalLoginState` 类。无需新增 secret——加密 key 与 Bearer 鉴权共享
`PROXY_COORDINATOR_TOKEN`，**轮换 token 即同时强制下次登录**（旧 cookie
解密失败 → DO 端返回 `cookie:null` → 下个 runner 走 `acquire_lease` 重登）。

### 13.4 Python 端配置

无需新增任何环境变量。`javdb/storage/login_state_client.py`
复用 `PROXY_COORDINATOR_URL` / `PROXY_COORDINATOR_TOKEN`；`setup_proxy_pool`
顺带 `setup_login_state_client`，未配置 / `/health` 失败时静默 fail-open
退化为「per-runner 各自登录」的旧行为。每个 runner 启动时生成一次
`runtime_holder_id = f"runner-<uuid>"`（`state.runtime_holder_id`）作为
lease 持有者标识，整个进程生命周期内保持不变。

### 13.5 故障排查

| 症状 | 排查 |
|---|---|
| 启动日志只见 `Proxy coordinator client initialised` 而无 `Login-state client initialised` | Worker 部署版本太旧，没有 `/login_state*` 路由——重新跑 §5 部署最新 Worker |
| 多个 runner 仍各自登录 | 检查 Worker 端 `wrangler tail` 是否看到 `/login_state/acquire_lease` 请求；常见原因：旧 client 没升级 / token 仅在部分 runner 注入 |
| `409 lease_required` warning | 旧的顺序 fallback 路径调 `attempt_login_refresh` 时没先 acquire——预期内的 fail-open，本 runner 仍能用 cookie，只是没有跨 runner 共享 |
| `invalidate no-op (current_version > our N)` | 版本竞态——其它 runner 先 publish 了新 cookie；poller 在下一 tick 拉取并自动同步，无需人工干预 |
| Cookie 频繁被刷掉 | 用户在浏览器里登录了同一账号——这是 JavDB 单会话约束；提高 `LOGIN_VERIFICATION_URLS` 命中率减少误检 |

### 13.6 回滚

软关：与 §8.1 一样，删除 `PROXY_COORDINATOR_URL` 即同时关掉 throttle 与
login-state 协调。

硬删：`wrangler delete --class-name GlobalLoginState`（仅删 v2 引入的
`GlobalLoginState`，不影响 v1 的 `ProxyCoordinator`）。

---

## 14. P1-A：跨 run proxy ban + CF bypass 共享（搭车 ProxyCoordinator）

第 0–13 节解决了**节流**与**登录**的跨 runner 协调。**P1-A** 进一步把
两类原本只在单 runner 内存里的状态搭车进 `ProxyCoordinator` DO：

| 状态 | 之前 | P1-A 之后 |
|---|---|---|
| `proxy_ban_manager` 黑名单 | session-scoped、进程死即清零 | 跨 run 持久化，默认 **3 天 TTL**（259_200_000 ms），到期自动解封 |
| `proxies_requiring_cf_bypass` | per-runner 字典 | 每个 runner 在下一次 `/lease` 时被动同步，避免重复探测 CF |

**零额外 DO 调用**——这两类信号都搭车在已有的 `/lease`（读路径）和
`/report`（写路径）上。

### 14.1 协议改动（向后兼容）

- `ReportRequest.kind` union 扩展为
  `"cf" | "failure" | "ban" | "unban" | "cf_bypass" | "success"`，body 加
  可选 `ttl_ms?: number` 与 `reason?: string`。
- `LeaseResponse` 加可选字段 `banned: boolean`（默认 `false`）、
  `banned_until: number | null`、`requires_cf_bypass: boolean`、
  `cf_bypass_until: number | null`。
- 老 Worker 不发新字段时 Python 客户端 dataclass 全部默认为
  「无信号」，行为与今天完全一致。

### 14.2 默认 TTL（`wrangler.toml [vars]`）

| 变量 | 默认 | 含义 |
|---|---|---|
| `BAN_TTL_MS` | `259200000` | 当 Worker 不能把 ban 原因映射到更具体 TTL 时的回退时长 |
| `CF_BYPASS_TTL_MS` | 由调用方按 `ttl_ms` 指定；`0` = 永久 | 与 `state.always_bypass_time` 语义一致 |

### 14.2.1 CF 自动封禁 (ADR-043)

| 变量 | 默认 | 含义 |
|---|---|---|
| `CF_AUTO_BAN_ENABLED` | `true` | 自动封禁持续过不了 CF 墙的代理。设为 `false` 可关闭。 |
| `CF_AUTO_BAN_THRESHOLD` | `6` | penalty 窗口内必须零成功的 CF 事件数达到此值后封禁。 |
| `CF_BAN_TTL_MS` | `21600000`（6 小时） | CF 自动封禁时长。刻意保持较短：CF IP 信誉通常恢复较快。 |
| `HARD_BAN_TTL_MS` | `691200000`（8 天） | 当 Worker 收到不带 `ttl_ms` 的 ban 报告时，JavDB 显式 IP 封禁的时长。 |

### 14.3 运维 cheat sheet

```bash
# 手动解封某代理（例如人工确认健康度恢复后提前重启探测）：
curl -H "Authorization: Bearer $PROXY_COORDINATOR_TOKEN" \
     -H "content-type: application/json" \
     -d '{"proxy_id":"JP-1","kind":"unban","reason":"manual"}' \
     "$PROXY_COORDINATOR_URL/report"

# 临时把代理标记为永久 CF bypass（直至 wrangler delete）：
curl -H "Authorization: Bearer $PROXY_COORDINATOR_TOKEN" \
     -H "content-type: application/json" \
     -d '{"proxy_id":"JP-1","kind":"cf_bypass","ttl_ms":0,"reason":"sticky"}' \
     "$PROXY_COORDINATOR_URL/report"

# 读取某代理的实时 ban / bypass 状态（需要 GET /state，仅调试用）：
curl -H "Authorization: Bearer $PROXY_COORDINATOR_TOKEN" \
     "$PROXY_COORDINATOR_URL/state?proxy_id=JP-1"
```

### 14.4 回滚

零代码改动：删除 `PROXY_COORDINATOR_URL` 即同时关掉 ban / bypass 共享，
spider 退回到内存黑名单 + per-runner CF 字典（即「PR 之前」的行为）。

---

## 15. P1-B / P2-A：MovieClaim DO（跨 runner detail 互斥 + 失败冷却）

### 15.1 解决的问题

两个并发 ingestion（例：DailyIngestion + 手动 AdHoc）对同一 actor 拉
同一 movie 的 `/v/<id>` 详情页时，进程内的 `_completed_entries`
**不跨 runner 协调**——双方都会发 HTTP、各自 6–20 s sleep、双倍 parser
开销。**P1-B** 引入新 DO 类 `MovieClaimState`，**按天分片**
（`idFromName("YYYY-MM-DD-Asia/Singapore")`），用单 key snapshot +
`cached` 内存层 + DO Alarm 每 10 min GC 实现。

**P2-A** 在同一 schema 上加 `fail_count` / `next_attempt_at` /
`last_error_kind`：detail-fetch 失败时通过 `/report_failure` 进入冷却
ladder（指数退避到 3 day cap），多次失败后变 dead-letter，其它 runner
在 `claim_movie` 时被直接拒绝。

### 15.2 协议端点

| 端点 | 用途 |
|---|---|
| `POST /claim_movie` | body `{ href, holder_id, ttl_ms, session_id? }` → `{ acquired, current_holder_id, expires_at, already_completed, cooldown_until?, last_error_kind?, fail_count?, staged_session_id? }`。Phase-1：`session_id` 与 `staged_complete{}` 中的 owner 匹配时返回 `already_completed=true`（同 session 幂等）；不匹配则不阻塞。 |
| `POST /release_movie` | body `{ href, holder_id }` 持有者释放 |
| `POST /complete_movie` | body `{ href, holder_id }` 标记完成（直接进 `completed_committed[]`，**legacy P1-B 路径**）；同时清除 P2-A 失败记录 |
| `POST /stage_complete_movie` | **Phase-1**：body `{ href, holder_id, session_id }` 写入 `staged_complete{}`（per-session）。成功后在 commit/rollback CLI 之前不进 `completed_committed[]`。 |
| `POST /commit_completed_movies` | **Phase-1**：body `{ session_id }`，把该 session 的 `staged_complete` 项整批升级为 `completed_committed[]`。`apps/cli/db/commit_session.py` 在 `db_mark_session_committed` 之后调用。 |
| `POST /rollback_staged_movies` | **Phase-1**：body `{ session_id }`，删除该 session 的 `staged_complete`。`apps/cli/db/rollback.py` 在回滚 reports/operations 后调用，最多重试 3 次；失败写入 `reports/D1/d1_drift.jsonl`，不阻塞 DB 回滚。 |
| `POST /report_failure` | body `{ href, holder_id, error_kind }` 进入冷却 / dead-letter |
| `GET /sweep_orphan_stages?older_than_ms=N&date=YYYY-MM-DD` | **Phase-1**：清理 `staged_complete{}` 中超过 `older_than_ms` 的 orphan 条目（服务端 floor 1 h，最大不限）。`apps/cli/db/sweep_claim_stages.py` 由 `StaleSessionCleanup.yml` cron 调度。 |
| `GET /movie_status?href=X&date=YYYY-MM-DD` | 调试 dump（包含 `staged_session_id` / `staged_at`） |

### 15.3 部署（与 §5 同步）

`wrangler deploy` 时新的 `[[migrations]] tag = "v3" new_sqlite_classes
= ["MovieClaimState", "RunnerRegistry"]` 会一次性创建 P1-B 与 P2-E 两
个新类（共享 v3 tag）。`wrangler.toml` 已添加 `MOVIE_CLAIM_DO`
binding 与 `[vars]` 段的 `MOVIE_CLAIM_TTL_MS`（默认 `1800000`，30 分）。

### 15.4 默认 `auto`：`MOVIE_CLAIM_ENABLED` 三态语义

> 自「movie-claim 自动启停」改造起，`MOVIE_CLAIM_ENABLED` 从「布尔开关」
> 升级为三态选择器，**默认值改为 `auto`**：GH Variable 不显式设置时即按
> 活跃 runner 数自动启停，移除原先「人工同步开关」的运维负担。

| 取值（大小写不敏感，首尾空格忽略） | 行为 |
|---|---|
| **`auto`（变量未设置时的新默认）** | 由 `RunnerRegistry` 通过 `register` / `heartbeat` 响应里的 `movie_claim_recommended` 字段驱动：`active_runners.length >= MOVIE_CLAIM_MIN_RUNNERS`（见 §15.4.1）时自动挂载 `global_movie_claim_client`，否则卸下。 |
| `true` / `1` / `yes` | **force_on** — 等同旧 P1-B 行为：启动时一次性挂载，忽略 registry 信号。运维显式想要「老语义」（例如混合升级窗口）时使用。 |
| `false` / `0` / `no` / **空字符串** | **off** — 永不挂载，与「未配置 DO」效果一致。`MOVIE_CLAIM_ENABLED=`（显式空）与「未设置」语义不同：前者强制 off，后者走 `auto`。 |

`auto` 模式下的客户端流程：

1. `setup_movie_claim_client` 创建 client + `/health` 检测通过后，**乐观挂载**到 `state.global_movie_claim_client`，并把同一引用存入 `_movie_claim_client_pending`。这样启动期（尚未拿到 registry 响应）依然有跨 runner 互斥保护，最坏成本是单 runner 部署的前 ~15 s 多付几次 claim DO 调用，首次 `register` 响应回灌后立即卸下。
2. `setup_runner_registry_client` 同步 `register` 拿到 `movie_claim_recommended` 后立刻喂入 `_apply_movie_claim_recommendation`，完成第一次「按 cohort 大小决定挂/卸」的判定。
3. `_runner_heartbeat_loop` 每个成功的 heartbeat / re-register 都把响应里的 `movie_claim_recommended` 再喂一次，实现 cohort 变化的边沿感知。

`force_on` 与 `off` 模式无视 registry 信号，前者维持挂载、后者维持空，日志格式照旧。

#### 15.4.1 服务端阈值 `MOVIE_CLAIM_MIN_RUNNERS`

Worker `wrangler.toml` `[vars]` 新增：

```toml
MOVIE_CLAIM_MIN_RUNNERS = "2"
```

`RunnerRegistry` 在 `register` / `heartbeat` 处理路径**先写自身记录、再读全集、再派生 `movie_claim_recommended = active_runners.length >= MOVIE_CLAIM_MIN_RUNNERS`**；由于 DO 串行执行，两个并发 `register` 的第二个一定能看到 ≥2，因此不存在「双方都看到 1」的漏判窗口。Worker 服务端把阈值同时回填到响应的 `movie_claim_min_runners` 字段，供 ops 直接看到当前生效的临界值。

阈值默认 2：单 runner 部署不需要互斥，两个或更多 runner 时自动启用。需要按部署规模调整时改 `wrangler.toml` 即可，无需改代码、无需改客户端。Worker 端对取值做了下限保护（`< 1` 视为非法），避免误把阈值设到 0 让 `recommended` 永远为 true 而失去「单 runner 关」的优化。

#### 15.4.2 漏锁窗口与 heartbeat 动态周期

`auto` 模式启动期最坏可能出现的「漏锁窗口」：peer 加入到我自己的 heartbeat 把信号回灌之间，本 runner 仍以为是单 runner、不挂载 client。为把这个窗口压到可接受范围，`_runner_heartbeat_loop` 使用**动态心跳周期**：

| 模式 / 状态 | 周期 | 兜底常量 |
|---|---|---|
| `force_on` / `off` | 60 s | `_RUNNER_HEARTBEAT_INTERVAL_SEC` |
| `auto` 且 `recommended=True` | 60 s | `_RUNNER_HEARTBEAT_INTERVAL_SEC` |
| `auto` 且 `recommended=False`（单 runner 状态） | 15 s | `_HEARTBEAT_INTERVAL_SINGLE_RUNNER_SEC` |

15 s 的周期把「peer 加入到本端感知」的最坏延迟压在 ~15 s，代价仅是单 runner 状态下 4× heartbeat 调用频率（对 singleton DO 来说成本可忽略，远低于每 detail 页 +2 claim DO 调用）。多 runner 状态恢复 60 s 标准周期。

实现细节：

- `RunnerRegistryUnavailable` / 其它 heartbeat 异常分支**不更新** `_movie_claim_last_recommended`，防止单次抖动把已挂载的 `global` 卸掉。
- `_apply_movie_claim_recommendation` 边沿触发 INFO 日志（`movie-claim auto: mounted/unmounted`），稳态（连续若干 heartbeat 都是同一信号）不重复打印。
- 全部状态切换持 `_movie_claim_lock`（`threading.Lock`），与 detail 路径并发安全。

### 15.5 跨日 ingestion 注意

shard date 由**任务发起时刻**派生（不是 claim 调用时刻），保证跨日
ingestion 不会因为越过午夜把同一 movie 路由到两个 shard 而失去互斥。

### 15.6 故障排查

| 症状 | 排查 |
|---|---|
| `Movie claim client not initialised` 但 `MOVIE_CLAIM_ENABLED=true` | Worker 部署版本太旧或 `/health` 失败；查看 `wrangler tail` 看是否有 `/movie_status` 404 |
| `auto` 模式下 ≥2 runner 已上线却看不到 `movie-claim auto: mounted` | Worker 派生字段算错（应当 register/heartbeat **先写后读**）；用 `scripts/verify_proxy_coordinator_deploy.sh` 抓两次 `register` 看响应里 `movie_claim_recommended` 是否随 cohort 变化；临时 fallback 把 GH Variable 设回 `MOVIE_CLAIM_ENABLED=true` 强制走 force_on 老语义 |
| 单 runner 部署却看到大量 `movie-claim auto: unmounted` | `auto` 模式启动期乐观挂载后被首次 `register` 信号卸下，属正常稳态过渡；只有反复 mount→unmount→mount 抖动才需要排查 RunnerRegistry GC TTL 是否过短 |
| 同一 movie 跨日被两个 runner 同时抓 | 客户端时区配置漂移；检查 `Asia/Singapore` 与 `path_helper.ensure_dated_dir` 是否一致 |
| 某 movie 「永远」claim 不到 | 该 href 进入 P2-A dead-letter（`fail_count >= 5`）；用 `complete_movie` 强制清除或等 24 h 自动 GC |
| Alarm GC 没触发 | DO 必须在第一次写入后才会注册 alarm；冷启动后第一次 claim 才开始 10 min 周期 |

### 15.7 回滚

- **三态切回 force_on**（最快）：GH Variables → `MOVIE_CLAIM_ENABLED=true`，等同旧 P1-B 老语义；忽略 registry 信号、不依赖 Worker 新字段（PR-1 未部署也能用）。
- **彻底关闭**：GH Variables → `MOVIE_CLAIM_ENABLED=false`（或 `0` / `no` / 空字符串）。`auto` / `force_on` 都失效，等同删除 DO。
- 软关 + 删类：`npx wrangler delete --class-name MovieClaimState`（不影响
  v1/v2/v3 的其它类）。
- Revert PR-2（客户端三态实现）：Worker 端新字段对老客户端无害，只是 `auto` 模式自动启停消失；运维需手动维护 `MOVIE_CLAIM_ENABLED=true` 与活跃 runner 数。

---

## 16. P2-E：RunnerRegistry（运维可观测 + 配置漂移检测）

### 16.1 解决的问题

多 runner 并发时无法回答：
- 「现在有几个 runner 在跑？」
- 「另一个 runner 的 `workflow_run_id` 是什么？」
- 「他们的 `PROXY_POOL_JSON` 跟我一致吗？」（**配置漂移**——原计划 P3-B
  的全部目的）

**P2-E** 新增 singleton DO `RunnerRegistry`（`idFromName("runners")`），
在 `setup_proxy_pool` 末尾 `register`，daemon 每 60 s `heartbeat`，
`atexit` `unregister`。DO 内 Alarm 每 5 min 清 `last_heartbeat <
now - 10 min` 的 stale runner。

### 16.2 协议端点

| 端点 | 用途 |
|---|---|
| `POST /register` | body `{ holder_id, workflow_run_id, workflow_name, started_at, proxy_pool_hash, page_range? }` → 返回所有当前 runner 的 `proxy_pool_hash[]` |
| `POST /heartbeat` | body `{ holder_id }` |
| `POST /unregister` | body `{ holder_id }` |
| `GET /active_runners` | 调试 dump |

### 16.3 配置漂移告警

`register` 响应中包含其它 runner 的 `proxy_pool_hash`。本 runner 启动
时若发现自己的 `sha1(PROXY_POOL_JSON)[:16]` 与现有某个 runner 不同，
会打一条 **WARNING**：

```text
PROXY_POOL_JSON drift detected: this runner=<my_hash> peers=[<other_hash>] —
two runners are working with different proxy pools, ban / claim coordination may be inconsistent
```

这是「轻量级」告警，不阻塞启动。运维需要做的是确认两个 GH Actions
workflow 的 `PROXY_POOL_JSON` Secret 是否同步更新。

### 16.4 部署

`wrangler.toml` 已添加 `RUNNER_REGISTRY_DO` binding。第一次 `wrangler
deploy` 时与 P1-B 共用 `[[migrations]] tag = "v3"` 一并创建。
`[vars]` 段：

| 变量 | 默认 | 含义 |
|---|---|---|
| `RUNNER_REGISTRY_ENABLED` | `"true"` | Worker 端总开关；GH Variables 同名变量优先 |
| `RUNNER_STALE_TTL_MS` | `600000` | heartbeat 超 10 分钟即视为 stale |

### 16.5 故障排查

| 症状 | 排查 |
|---|---|
| `Runner registry client not initialised` | 同 §15.6 第 1 行 |
| `unregister failed: HTTP 503` | atexit 钩子；预期内（容错），不影响 5 min 后的 alarm GC |
| `proxy_pool_hash` 全部不同 | 多 workflow 的 Secret 没同步；提交 PR 把 `PROXY_POOL_JSON` 拉成 reusable workflow 输入 |

### 16.6 回滚

- 软关：GitHub Variables → `RUNNER_REGISTRY_ENABLED=false`（或删除
  `PROXY_COORDINATOR_URL`）。
- 完全删类：`npx wrangler delete --class-name RunnerRegistry`。

---

## 17. P2-C：登录配额跨 runner 冷却

### 17.1 解决的问题

`login_total_budget`（`state.py`）按当前 run 的
`len(PROXY_POOL) * LOGIN_ATTEMPTS_PER_PROXY_LIMIT` 计算。即便有
`GlobalLoginState.acquire_lease` 串行化，N 个 runner 同一天仍会按
**各自的 budget** 独立累加 attempt——5 个 runner × 5 attempt = 25 次
登录尝试，远超 JavDB 风控阈值。

**P2-C** 在 `GlobalLoginStateData` 加 `recent_attempts[]`（24 h 滚动窗口
+ 缓冲上限），在 `acquire_lease` 超阈值时**仍授予 lease 但同时返回
`cooldown_until_ms > 0`**。Python 端 `LoginCoordinator` 检测到
cooldown 即刻 release lease，且不发起登录：

- 若没有其他 runner 持有 lease，且 DO 中没有比本 runner 更新的 cookie（若对端
  已发布过，task 会被 park，由 poller 采用该 cookie），冷却解除前不会有人发布
  cookie，因此
  `LoginRequired` task 立即按登录失败处理（临时运行随后以
  `ADHOC SPIDER FAILED` 退出码 1 结束），而不是让整个运行卡住 30 分钟冷却期。
- 若其他 runner 持有 lease，task 投入 `_pending_login_tasks` deque；daemon
  `_poll_login_state_loop` 每 3 s 轮询，在该 runner 发布、释放 lease 或
  cooldown 解除时重新分发。

### 17.2 协议改动（向后兼容）

- `AcquireLeaseResponse` 加可选字段 `cooldown_until_ms?: number`、
  `recent_attempt_count?: number`（默认 0，老 client 忽略）。
- 新增 `POST /login_state/record_attempt` body `{ holder_id, proxy_name,
  outcome }`，publisher 在 `publish` 成功 / 失败时调用一次，让 DO 累积
  attempt。

### 17.3 默认配置（`wrangler.toml [vars]`）

| 变量 | 默认 | 含义 |
|---|---|---|
| `LOGIN_COOLDOWN_THRESHOLD` | `"5"` | 24 h 内 ≥5 次失败 attempt 触发 cooldown |
| `LOGIN_COOLDOWN_WINDOW_SEC` | `"3600"` | 滚动窗口 1 小时 |
| `LOGIN_COOLDOWN_DURATION_MS` | `"1800000"` | 命中后所有 runner 暂停 30 分钟 |

### 17.4 故障排查

| 症状 | 排查 |
|---|---|
| spider 日志出现 `P2-C login cooldown active and no runner is logging in — treating task as login failure` | 预期行为：冷却期内需要登录的页面会快速失败。查 `wrangler tail` 确认 cooldown_until_ms 是否合理，并修复反复登录失败的原因（例如验证码识别） |
| Cooldown 过频触发 | 调高 `LOGIN_COOLDOWN_THRESHOLD` 或 `LOGIN_COOLDOWN_WINDOW_SEC` |
| 老 Worker 不返回 `cooldown_until_ms` | Python 客户端默认 0 即「无冷却」，行为与今天一致 |

### 17.5 回滚

软关同 §8.1（删 `PROXY_COORDINATOR_URL`）。Worker 端只想关 P2-C 不关
其它的话：把 `LOGIN_COOLDOWN_THRESHOLD` 设为一个很大的数（例 `99999`）
然后 `wrangler deploy`。

---

## 18. P2-D：代理池跨 run 健康度评分

### 18.1 解决的问题

`ProxyPool` 在单 run 内统计 `success/fail/latency`，跨 run 不持久化。
**P2-D** 在 `ProxyCoordinator.CoordinatorState` 加
`successEvents[] / failureEvents[] / latencyEma`，每次 `/lease` 响应里
捎带派生 `health` 字段（`success_count / failure_count /
latency_ema_ms / score ∈ [0,1]`）。Python 端 `ProxyPool.get_next_proxy`
当且仅当 `coordinator` 已配置时切换为**健康度加权随机**——好代理被选
中概率显著更高，坏代理仍有 5% 地板概率获得流量以便恢复。

### 18.2 协议改动（向后兼容）

- `ReportRequest.kind` union 加 `"success"`，body 加可选
  `latency_ms?: number`。
- `LeaseResponse` 加可选 `health: { success_count, failure_count,
  latency_ema_ms, score } | null`（老 client 忽略；新 client 在缺字段
  时退回到 0.5 中性分）。
- 写路径同步刷新 `cached`，避免同 instance 后续 `/lease` 读到旧值。
- `GET /recommend_proxy` 的 recommendation 行新增 ADR-023 的可选 shadow
  字段：`heuristic_score`、`model_score`、`confidence`、`reason_code`、
  `cooldown_until` 和 `model_version`。Phase 1 **不会**按 `model_score`
  排序；现有 `score` 字段仍然是排序依据。

### 18.3 客户端集成

- `request_handler.RequestHandler._do_request` /
  `_do_request_curl_cffi` 在每次目标站点 HTTP 完成时调
  `coord.report_async(proxy_id, "success"|"failure",
  latency_ms=elapsed_ms)`。`failure` 只影响健康评分，不影响惩罚；404
  完全不上报。**CF bypass service 调用不计入**（避免本地
  bypass 的延迟污染代理质量评分）。
- `setup_proxy_pool` 末尾把
  `coordinator.get_proxy_health_score` 注入 Python `ProxyPool` 的
  `health_provider`；Rust 池暂保留 round-robin（不影响正确性）。

### 18.4 调参建议

健康度评分公式（`proxy_coordinator.ts` `computeHealthSnapshot`）：
- `ratio = success_count / (success_count + failure_count)`
- `latency_penalty = clamp((latency_ema_ms - 500) / 10000, 0, 0.5)`
- `score = ratio - latency_penalty`（无样本时 `score = 0.5`）

ADR-023 Phase 1 只把 shadow policy 字段用于可观测性。运维可以在
`/recommend_proxy` 响应中对比 `heuristic_score` 和 `model_score`，观察
policy 会在哪些场景下产生分歧；真正改变代理排序要等后续 rollout flag
阶段。

ADR-023 Phase 2 新增两个 Worker 变量：

| 变量 | 默认值 | 含义 |
|---|---|---|
| `RECOMMEND_PROXY_POLICY_MODE` | `"shadow"` | `"shadow"` 保持现有 heuristic 排序；`"policy"` 按 blended `rank_score` 排序。 |
| `RECOMMEND_PROXY_EXPLORATION_FLOOR` | `"0.02"` | policy 模式下可用代理的最低 rank score，服务端最高限制为 0.2。 |

回滚只需要改一个 Worker 变量：设置
`RECOMMEND_PROXY_POLICY_MODE = "shadow"` 并重新部署。Python 客户端无需变更，
因为客户端仍然读取稳定的 `score` 字段。

如需更激进（坏代理更快被旁路），可在 Python 端把
`ProxyPool._safe_health_score` 的地板从 `0.05` 降到 `0.01`；如需更
保守（避免抖动），可把权重做平方：`weights[i] **= 2`。

### ADR-023 Rollout Gate

在把 `RECOMMEND_PROXY_POLICY_MODE` 从 `"shadow"` 切到 `"policy"` 前：

1. 对活跃代理池调用 `/recommend_proxy?proxy_ids=<ids>&include_unhealthy=1`，
   检查 `policy_summary`。
2. 当 `policy_summary.rollout_gate` 是 `blocked_global_instability` 时，
   不要启用 policy mode。
3. 如果 `disagreement_count` 很高，把它当成 review 信号：对比最大分歧项的
   `heuristic_score`、`model_score`、`rank_score` 和 `reason_code`。
4. 先只启用一个部署窗口，然后观察 ban rate、`cf_bypass` rate、Session
   committed rate 和 request success rate。
5. 回滚方式是把 `RECOMMEND_PROXY_POLICY_MODE = "shadow"` 并重新部署。

Smoke check：

```bash
curl -sS -H "Authorization: Bearer $PROXY_COORDINATOR_TOKEN" \
  "$PROXY_COORDINATOR_URL/recommend_proxy?proxy_ids=P1,P2&include_unhealthy=1" \
  | jq '.policy_summary, .recommendations[] | {proxy_id, score, rank_score, reason_code}'
```

### 18.5 回滚

软关同 §8.1。Worker 端不能单独「只关 P2-D 保留 P1-A」——它们共用同一
DO；如有需要可在 Python 端把 `ProxyPool.set_health_provider(None)` 调
用注释掉，pool 即退回 round-robin（仍然继承 P1-A 的 ban/bypass）。

---

## 19. Post-deploy 烟雾测试脚本

仓库内提供
[`scripts/verify_proxy_coordinator_deploy.sh`](../../../../scripts/verify_proxy_coordinator_deploy.sh)
作为 `wrangler deploy` 之后、触发真实 AdHocIngestion 之前的快速健康
检查。脚本对 4 个 DO 类的关键端点各发一次 canary 请求，逐行打印
PASS/FAIL：

```bash
PROXY_COORDINATOR_URL=https://your-worker.workers.dev \
PROXY_COORDINATOR_TOKEN=$(wrangler secret list | grep TOKEN ...) \
    ./scripts/verify_proxy_coordinator_deploy.sh
```

期望输出末尾：

```text
RESULT: all DO classes responded OK.  Safe to trigger AdHocIngestion.
```

任何 FAIL 都意味着某个 DO 类没正确部署（migration tag 错配、binding
没生效、token 写错等），**先解决再触发 AdHocIngestion**，避免一次跑
30+ min 后才发现登录或 claim 全部 fail-open 退化。

之后触发一次 AdHocIngestion，在它的 GH Actions 日志中应看到 4 行
`… client initialised`：

| 日志行 | 来自 |
|---|---|
| `Proxy coordinator client initialised: base_url=…` | `setup_proxy_coordinator` |
| `Login-state client initialised: base_url=…, holder_id=…` | `setup_login_state_client` |
| `Movie-claim client initialised: base_url=…, mode=auto\|force_on` | `create_movie_claim_client_with_mode_from_env`（除 `MOVIE_CLAIM_ENABLED=false/0/no/空字符串` 外都会出现）|
| `Movie-claim client optimistically mounted (auto, awaiting registry signal): base_url=…, holder_id=…` | `setup_movie_claim_client`（仅 `auto` 模式） |
| `Movie-claim client mounted (force_on): base_url=…, holder_id=…` | `setup_movie_claim_client`（仅 `force_on` 模式） |
| `movie-claim auto: mounted (active_runners >= threshold)` | `_apply_movie_claim_recommendation`（`auto` 模式 cohort 跨过阈值时）|
| `movie-claim auto: unmounted (active_runners < threshold)` | `_apply_movie_claim_recommendation`（`auto` 模式跌回单 runner 时）|
| `Runner-registry client initialised: base_url=…, holder_id=…, …` | `setup_runner_registry_client` |

最后：从 GH Variables 删 `PROXY_COORDINATOR_URL`，再触发一次 run，
应该看到：

```text
Proxy coordinator not configured (PROXY_COORDINATOR_URL/TOKEN unset) — using local throttling only
```

且 spider 行为与 PR 之前完全一致——**这是用户「确保未配置 DO 时回退
默认机制」契约的最终验证**。

---

## 20. W2：多 Runner 加固（运维说明）

本节记录 W2（多运行时兼容性）工作流引入的运维可见行为变更。所有变更**向后兼容**——旧 Worker 和旧 Python 客户端继续正常工作，但新行为仅在两端同时更新后激活。

### 20.1 MovieClaim Href 子分片（W2.2）

**变更前**：每天一个 DO 实例（`claims-YYYY-MM-DD`）。
**变更后**：每天按 `djb2(href) % N` 细分为 `NUM_CLAIM_SHARDS`（默认 4）个子分片，生成 `claims-YYYY-MM-DD-0` 到 `claims-YYYY-MM-DD-3` 的 DO 实例。

**原因**：5 个并行 runner 下，单个 per-day DO 成为序列化瓶颈（DO 单线程处理请求）。子分片将负载分散到 N 个实例。

**配置**（`wrangler.toml [vars]`）：

```toml
NUM_CLAIM_SHARDS = "4"    # 默认值；设为 "1" 禁用子分片
```

**迁移兼容**：session 级操作（`/commit_completed_movies`、`/rollback_staged_movies`、`/sweep_orphan_stages`）会扇出到**所有子分片 + 遗留日期分片**。已写入旧 `claims-YYYY-MM-DD` 分片的 claim 在 commit/rollback 时仍能被发现，无需手动迁移。

**Free tier 影响**：每个活跃日期的 DO 实例数从 1 增加到 (1 + N)（默认 5）。远低于 500k 实例限制，但扇出操作会按比例增加 DO 请求数。

### 20.2 Coordinator 降级熔断器（W2.3 + W2.1）

**变更前**：coordinator 失败时前 3 次记录 ERROR，之后静默回退到本地 throttle（每次调用仍尝试 HTTP 并等待超时）。
**变更后**：连续 `_DEGRADE_THRESHOLD`（3）次失败后熔断器**断开**——完全跳过 coordinator 调用 `_recovery_probe_sec`（300 秒）。冷却后发送单次**半开探测**。成功则关闭熔断器；失败则重新断开。

**运维可见日志**：

| 日志级别 | 消息 | 含义 |
|---|---|---|
| ERROR | `Coordinator unavailable (#N)` | 第 1-3 次失败（熔断器仍关闭，每次调用仍重试） |
| WARNING | `Circuit breaker open: coordinator degraded after N failures` | 熔断器断开——300 秒内跳过 coordinator 调用 |
| INFO | `Circuit breaker half-open: probing coordinator` | 恢复探测中 |
| INFO | `Circuit breaker closed: coordinator recovered` | 探测成功——恢复正常运行 |

降级期间 **Runner Scale** 生效：每个 runner 的 `TripleWindowThrottle` 将 `long_max` 和 `extra_max` 除以活跃 runner 数量（来自最后一次成功的心跳）。防止 N 个 runner 在无 coordinator 协调时集体超出单 runner 速率限制。

### 20.3 DO Alarm 批量限制（W2.4）

**变更前**：10 分钟 GC alarm 一次性遍历所有 claims + failures。高负载日积累数千条记录时可能超出 free tier 30 秒 CPU 限制。
**变更后**：alarm 每次最多处理 **500 条记录**。如有剩余，60 秒后触发追赶 alarm。同时修复了 `alarmScheduled` 未重置导致无法重新调度的 bug。

**运维影响**：高 claim 量的日期可能在 DO 日志中观察到多次 60 秒间隔的 alarm。这是正常的追赶行为，不是错误。

### 20.4 常数时间 Token 比较（W2.5）

`constantTimeEqual` 不再在 token 长度不同时提前返回。比较现在 XOR 长度并遍历到 `max(a.length, b.length)`，防止通过时序侧信道泄漏 token 长度。

### 20.5 RunnerRegistry Prune 持久化（W2.6）

`handleActive()`（`GET /active_runners` 处理器）现在在清理过期 runner 后持久化状态。之前过期条目从内存移除但未写回存储，导致下次 DO 唤醒时重新出现。

### 20.6 Stage 时间戳保留（W2.7）

Runner 在未持有活跃 claim（claim TTL 已过期）时 re-stage 电影，原始 `ts` 现在被保留而非刷新为当前时间。防止孤儿无限累积——`sweep_orphan_stages` 可以根据原始时间戳最终清理真正被遗弃的 stage。

### 20.7 心跳 Runner 数量（W2.1）

心跳响应现在包含 `active_runners_count`（prune 后的快照）。Python 客户端将其传播到 `MovieSleepManager.set_active_runners()`，缩放 `TripleWindowThrottle` 限制。该字段在 `alive=false`（被驱逐）响应路径中也存在，使被驱逐的 runner 在重新注册前仍能正确缩放 throttle。

## 21. ADR-008：Session 上报、告警与可操作 Dashboard（阶段 1 + 2）

ADR-008 弥合 Coordinator 与 CICD 仓库之间的运维断层。分两个阶段在同一 Cloudflare Worker 上滚动上线；两阶段都向后兼容（旧 Python 客户端无需改动即可继续工作）。

### 21.1 解决什么问题

两个运维痛点驱动此次工作：

1. **Pipeline 失败可视性**：runner 在 session 中途失败时，dashboard 仅显示"先活后无"，运维需要交叉对照 D1 `ReportSessions` 与 GitHub Actions 日志才能知道哪里失败、为何失败。
2. **缺少可操作面**：清除异常 CF 状态、封禁抖动代理、为发版冻结 pipeline 都要用 `wrangler` 命令。Dashboard 是只读的。

### 21.2 做了什么

**阶段 1 — 可观测性 + 简单 mutation**（不依赖 Python 消费端）：

- Runner 主动上报 session 生命周期。每次 `register` / `heartbeat` / `unregister` 携带可选 `session` 字段（`session_id`, `status`, `write_mode`, `failure_reason`, `report_type`）。Worker 将其 upsert 到 `RunnerRegistry` 内的 `sessions` SQLite 表。Dashboard 渲染三段：**Active**、**Recent Failures (24h)**、**Recent Committed**。
- 告警与 webhook 出口。三个触发源发送 alert：
  - `session_failed` — runner 上报 `status: "failed"`。
  - `ban_spike` — 单个代理 1 小时内被 ban `ban_spike_threshold` 次（按小时桶 idempotent）。
  - `login_cooldown` — `GlobalLoginState` 进入 P2-C cooldown。
  - 加上 `manual_test`（dashboard "Test alert webhook" 按钮）。
  每条 alert 写入 `alert_history` 表，并 POST 到 `alert_webhooks_json` 配置的所有匹配 webhook。重试：2 次指数退避（1 秒 / 3 秒），单 webhook 10 秒超时。Alert id 是 idempotent 的（`sessfail-<session_id>`, `banspike-<proxy_id>-<hour_bucket>`, `logincd-<cooldown_until_ms>`），同一事件再次发生不会重复。
- Dashboard 顶部 banner 显示未确认的 alert；**Ack** 按钮翻转 `ack` 标志（历史永远保留，仅 banner 不再显示）。
- 不依赖 Python 消费端的 mutation 按钮：
  - **Ban proxy** / **Unban proxy** — 代理表每行。走 `POST /proxies/ban`（包装 `/report kind=ban`）和 `POST /proxies/unban`。
  - **Force re-login** — 通过 `POST /login/invalidate_force` 清当前 cookie。下一个 runner 自动重新登录。
  - **Pause pipeline 1h / 3h / 6h / 24h** — 在 ConfigState 写入 `pipeline_paused_until`。Spider 启动时检测并 exit 0 + 写入 marker 文件。
  - **Test alert webhook** — 触发 `POST /alerts/test` 以验证 webhook 接收方。

**阶段 2 — 运行时信号 + 行内配置编辑**（依赖 W6.A.1/W6.A.2 已落地的 Python 消费端）：

- **Throttle global x2 / x4** 按钮发送 `POST /signal { kind: "throttle_global", factor, ttl_ms }`。Spider 的 `_apply_active_signals` 在每次心跳时调和：`MovieSleepManager.set_global_factor(factor)` 将每个 worker 的 sleep 范围按倍率扩大。在信号有效期间启动的 runner 会立即应用它。
- **Pause all runners** 发送 `POST /signal { kind: "pause_all", ttl_ms }`。每个 worker 完成当前页面后等待，直至 TTL 过期；恢复后，在下一次心跳后的 5 秒内继续。
- **Resume (clear signals)** 发送 `POST /signal { kind: "resume" }`。Worker 一次性清除所有活跃信号。
- **Inline config edit** — 每个 config key 旁有 `[edit]` 按钮。以 audit 友好的 `{ key, value, reason }` 单键格式 PATCH `/config`，每次改动在 `config_audit_log` 留下一条行。

### 21.3 配置项

新增 `CONFIG_ALLOWED_KEYS`（通过 PATCH `/config` 设置）：

- `alert_webhooks_json` — JSON 编码的 `Array<{url, kinds: AlertKind[]}>`。空字符串禁用所有 webhook。URL 必须是 `https://`。
- `ban_spike_threshold` — 整数；默认 1 小时内 3 次 ban 触发 `ban_spike`。
- `pipeline_paused_until` — 墙钟 ms 时间戳（字符串）。Runner 启动时若该值在未来，立即退出。
- `pipeline_pause_reason` — 自由文本，向因 pause 退出的 runner 展示。

新环境变量（`wrangler.toml [vars]`）：`BAN_SPIKE_THRESHOLD` — `ban_spike_threshold` ConfigState 键未设置时的 fallback。

Webhook 配置示例：

```bash
# Send only session_failed + login_cooldown to Slack, everything to Discord
curl -X PATCH https://proxy-coordinator.example.workers.dev/config \
  -H "Authorization: Bearer $PROXY_COORDINATOR_TOKEN" \
  -H "content-type: application/json" \
  -d '{"key":"alert_webhooks_json","value":"[{\"url\":\"https://hooks.slack.com/...\",\"kinds\":[\"session_failed\",\"login_cooldown\"]},{\"url\":\"https://discord.com/api/webhooks/...\"}]","reason":"alert routing"}'
```

### 21.4 新增 API 端点（阶段 1 + 2）

读（cookie 或 Bearer 鉴权）：

- `GET /sessions?since_ms=&limit=` — 三段 session 行。
- `GET /alerts?since_ms=&limit=` — alert 历史（ts 降序）。
- `GET /ops/snapshot` — 现包含 `sessions` 与 `alerts` 块。

Mutation（cookie 或 Bearer 鉴权）：

- `POST /alerts/ack` — body `{id}`。将该行 `ack` 置 1。
- `POST /alerts/test` — body `{summary?}`。记录并分发一条 `manual_test` alert。
- `POST /proxies/ban` — body `{proxy_id, ttl_ms?, reason?}`。包装 `/report kind=ban`。
- `POST /proxies/unban` — body `{proxy_id, reason?}`。包装 `/report kind=unban`。
- `POST /login/invalidate_force` — 读当前 version 后强制 invalidate。下一个 runner 重新登录。
- `POST /signal` — 见上方阶段 2；W5.4 已存在，本阶段经 dashboard cookie 也能调用。

### 21.5 运维 SOP

日常操作：

- **凌晨 3 点 pipeline 失败了，想知道原因** -> 打开 dashboard，滚到 **Sessions -> Recent Failures (24h)**，悬停 `failure_reason` 列。点 GH run id 跳到日志。
- **某代理开始全部被 ban** -> 在代理表找到它，点 **Ban** 并设 TTL（如 6h）。下次 `/lease` 立即返回 `banned=true`。Cloudflare 日志若同时没触发 `ban_spike` 说明阈值刚好。
- **所有 runner 登录都失败** -> 点 **Force re-login**。下一个 runner 获取 lease、登录、发布新 cookie。在 History 抽屉里看 login 审计日志。
- **发版需要冻结抓取** -> 点 **Pause pipeline · 1h**（或更长）。已运行的 pipeline 跑完，新 GitHub Actions 立即 exit 0 + 写 marker。手动 resume 或等 TTL。

阶段 2（运行时信号 — 在一次心跳约 60 秒内生效）：

- **整批 runner 撞上 CF 风暴** -> **Throttle global x2**，30 分钟。观察 dashboard 的 ban + CF 图表回落。冷却后 **Resume**。
- **被反爬检测了** -> **Pause all runners**，15 分钟。所有 worker 在下次心跳时立即停止派发新请求。in-flight 请求正常完成。

### 21.6 Webhook 负载格式

Worker 发送的 JSON 示例：

```json
{
  "id": "sessfail-20260516T180000.123456Z-abcd-ef12",
  "kind": "session_failed",
  "ts": 1747416000000,
  "severity": "warning",
  "summary": "Session 20260516T180000.123456Z-abcd-ef12 failed (workflow=DailyIngestion, write_mode=audit, holder=runner-abc123)",
  "details": {
    "session_id": "20260516T180000.123456Z-abcd-ef12",
    "workflow_run_id": "12345678",
    "workflow_name": "DailyIngestion",
    "write_mode": "audit",
    "failure_reason": "spider crash: connection reset",
    "holder_id": "runner-abc123"
  }
}
```

Webhook 接收端按 `kind` 路由。重试 2 次指数退避 + 单请求 10 秒超时——超过则 webhook 路径放弃（`alert_history` 中仍有记录可在 dashboard 查看）。

### 21.7 回滚

阶段 1 mutation 与阶段 2 信号互相独立，任一可单独下线。

- **禁用 webhook**：PATCH `/config { key: "alert_webhooks_json", value: "" }`。Alert 仍然进入 `alert_history` 供 dashboard 显示。
- **禁用 session 上报**：将 Python 客户端回滚到 ADR-008 之前的版本。Worker 静默丢弃缺失/损坏的 session payload —— 旧客户端向前兼容。
- **禁用 dashboard mutation 按钮**：删除 `dashboard_html.ts` 中的 `data-op="..."` 属性或回滚该文件。端点保留，仅 UI 消失。
- **完全回滚**：删除 DO 存储中的 `sessions` + `alert_history` 表，回滚源码。无需改 `wrangler.toml`（没有新 DO binding）。

### 21.8 阶段 3 —— MovieClaim / WorkDistributor 面板 + 响应式 UI

阶段 3 给现有 DO 已有的三类数据加上了 dashboard 展示面。无新 binding，无 schema 迁移，纯消费已有数据。

**Today's Claims 面板** —— 读 `GET /movie_claim/stats?date=YYYY-MM-DD`，跨当日所有 sub-shard 扇出聚合。六个数字：

- `claims_active` —— 未过期的进行中 claim
- `staged_count` —— Phase-1 协议下等待 commit/rollback 的 staged 完成数
- `completed_committed_count` —— 当日完成的电影（badge 显示该数）
- `failures_count` —— 至少失败过一次的不同 href 数
- `in_cooldown_count` —— `next_attempt_at > now` 的 href 数
- `dead_lettered_count` —— 超过 `MOVIE_CLAIM_DEAD_LETTER_THRESHOLD` 的 href 数

`dead_lettered_count` 偏高是经典的"该查了"信号 —— 同一批 href 在所有 runner 上都失败，整个集群撞上了抓取上限。

**Work queue 面板** —— 读 WorkDistributor DO 早已提供的 `GET /work/stats`。四个数字：

- `queue_size` —— 总条目数（visible + leased）
- `visible` —— 可被 claim 的条目
- `leased` —— 被 visibility lease 持有的条目
- `oldest_enqueued_at_ms` —— 最久未消费条目的年龄；超过 30 分钟标红

Spider 的 `fetch_engine` 当前还没切到走 WorkDistributor 消费，但面板依然展示，用以观测后续切换。

**响应式布局** —— 三处改动：

- 抽屉宽度限制为 `min(360px, 95vw)`，适配窄屏移动设备。
- 新增 `@media (max-width: 480px)` 断点：缩小内边距、统计区改为 2 列、表格横向滚动、首列 sticky 让代理名可见。
- uPlot 图表宽度从其 `.chart-body` 容器的 `clientWidth` 派生，单个 `ResizeObserver` 在容器尺寸变化时调 `chart.setSize()`。不再硬编码 360px。

**阶段 3 明确不做的**：

- 主动代理健康检查 —— 占用 Free plan 出站流量。
- KV/D1 后端的代理池注册表（`/add_proxy` / `/remove_proxy`）—— 需 Paid plan。后来改在 RunnerRegistry DO 中实现，见[第 22 节](#22-代理名册adr-065)。
- Dashboard 角色分权 —— 当前单一 `DASHBOARD_PASSWORD` 足够。
- 切换 `fetch_engine` 走 WorkDistributor 消费 —— 独立决策点，面板已就绪即可。
- GlobalLoginState 主动 cookie 探活 —— 沿用现有的 spider 触发重新登录路径。

### 21.9 阶段 3 回滚

- **隐藏 MovieClaim 面板**：删除 `dashboard_html.ts` 中 `id="movie-claim-stats"` 与 `renderMovieClaimStats`。`/movie_claim/stats` 端点保留可被 curl。
- **隐藏 Work queue 面板**：同上，删除 `id="work-stats"` 与 `renderWorkStats`。
- **回退图表自适应**：恢复 `chartOptions` 中的 `width: 360` 常量并删除 `ResizeObserver` 块。图表回到固定尺寸，移动端可用性下降。
- **完全回滚**：把 `src/movie_claim_state.ts`、`src/index.ts`、`src/dashboard_html.ts` 回到阶段 3 之前的提交。无 DO 存储变更 —— `handleClaimStats` 是只读方法。

## 22. 代理名册（ADR-065）

coordinator 可以保存代理池，因此增删代理时不再需要修改 `PROXY_POOL_JSON`
secret。GitHub Actions 在生成 `config.py` 时读取名册。Worker 只保存列表，
从不连接代理，代理服务器上也不需要额外运行任何程序。

### 22.1 一次运行使用哪个代理池

| `PROXY_POOL_JSON` secret | 代理池 |
|---|---|
| 包含代理 | 使用 secret，**忽略名册** |
| `[]` | 不使用代理 |
| 未设置，已配置 coordinator | 使用名册 |
| 未设置，也没有 coordinator | 不使用代理，并输出警告 |

生成配置的步骤会在日志中写明来源，例如
`Proxy pool: 8 proxies from the coordinator roster`。运行开始后代理池不再变化，
名册的改动从下一次运行起生效。

如果尝试 3 次仍无法读取名册：

- 抓取和探测类工作流在生成配置的步骤失败，除非这次运行关闭了所有代理开关。只修改 schema 的
  `Migration` 和按名称解封的 `ProxyUnban` 也会继续。
- `QBFileFilter`、`RollbackD1` 和 `StaleSessionCleanup` 在没有代理的情况下继续，
  并输出警告。

### 22.2 设置 Worker secret

先部署 Worker。如果有更新的版本只上传而未部署（例如 Cloudflare 为分支执行的构建），
`wrangler secret put` 会报错 `the latest version of your Worker isn't currently deployed`。

```bash
openssl rand -hex 32    # 在密码管理器中保存一份
wrangler secret put PROXY_POOL_ENCRYPTION_KEY

# 可选。请保存一份，部署脚本需要用到。
openssl rand -hex 32
wrangler secret put PROXY_REGISTER_TOKEN
```

- `PROXY_POOL_ENCRYPTION_KEY` 用于加密保存的代理地址。**丢失或更换后，
  所有地址都要重新录入。**
- `PROXY_REGISTER_TOKEN` 供部署脚本使用，只能添加代理，不能做其他操作。
  不要把 `PROXY_COORDINATOR_TOKEN` 放到代理服务器上。

### 22.3 管理代理

在 dashboard 的**代理名册**面板中可以添加、修改、排序和删除代理。地址始终以
打码形式显示。修改时，留空的字段保持原值。

在代理的部署脚本中注册代理（可以重复运行）：

```bash
# 先测试代理，再注册。
curl -fsS --max-time 20 -x "$PROXY_URL" -o /dev/null https://www.cloudflare.com/cdn-cgi/trace
jq -n --arg name "$PROXY_NAME" --arg http "$PROXY_URL" '{name: $name, http: $http}' |
  curl -fsS -X POST "$PROXY_COORDINATOR_URL/proxy_pool" \
    -H "Authorization: Bearer $PROXY_REGISTER_TOKEN" \
    -H 'Content-Type: application/json' --data @-
```

用不同的地址注册已有的名称会返回 `409`，请在 dashboard 中修改。密码中的特殊字符
需要百分号编码（`@` 写作 `%40`）。名册最多保存 32 个代理。全部请求和响应码见
[Worker README](https://github.com/TongWu/JAVDB_AutoSpider_Proxycoordinator#proxy-roster-adr-065)。

`CF_BYPASS_PORT_MAP_JSON` 以代理地址而不是名称为键。修改代理地址时，也要更新其中
对应的条目。

### 22.4 从 secret 切换到名册

GitHub 不会显示已保存的 secret，因此你需要自己保存的 `PROXY_POOL_JSON` 内容。

请在部署 Worker 并设置 `PROXY_POOL_ENCRYPTION_KEY`（22.2）之后操作。需要 `jq` 和 `python3`。

1. 把内容保存为 `proxy_pool.json`，并转换成标准 JSON。文件可以是 JSON，也可以是
   `config.py` 中的 `PROXY_POOL` 列表，带不带 `PROXY_POOL =` 都行。
   最后一条命令按顺序输出代理名称，被注释掉的条目不会出现。
   `install` 让新文件只有你自己可读。

```bash
install -m 600 /dev/null proxy_pool.converted.json
python3 - proxy_pool.json > proxy_pool.converted.json <<'PY'
import ast, json, sys
text = open(sys.argv[1], encoding="utf-8").read().strip()
try:
    pool = json.loads(text)
except ValueError:
    pool = ast.literal_eval(ast.parse(text).body[-1].value)
json.dump(pool, sys.stdout, ensure_ascii=False, indent=2)
PY
jq -r '.[].name' proxy_pool.converted.json
```

2. 设置 Worker 地址和主 token。`PROXY_REGISTER_TOKEN` 不能修改已有条目，不要在这里使用。
   地址末尾不要带斜杠。运行 `read` 后粘贴 `PROXY_COORDINATOR_TOKEN` 并回车，屏幕上不会显示内容。

```bash
export PROXY_COORDINATOR_URL='https://你的-worker-地址'
read -rs PROXY_COORDINATOR_TOKEN
```

3. 导入代理：

```bash
jq -c '.[] | .https //= ""' proxy_pool.converted.json | while read -r entry; do
  curl --fail-with-body -sS -X POST "$PROXY_COORDINATOR_URL/proxy_pool" \
    -H "Authorization: Bearer $PROXY_COORDINATOR_TOKEN" \
    -H 'Content-Type: application/json' --data "$entry" ||
    { echo "stopped at $(jq -r .name <<<"$entry")"; break; }
  echo
done
```

   新代理会返回 `"status":"created"`。遇到第一个被拒绝的条目时循环会停止。修正后重新运行即可。
   每次运行都会发送全部条目，文件中的值会覆盖名册里的值，包括在 dashboard 中做的修改。
   `.https //= ""` 让没有 `https` 的条目使用自己的 `http` 地址，即使名册里原来是别的地址。

4. 在 dashboard 中核对名称、顺序和数量。`LOGIN_PROXY_NAME` 通过名称引用代理。
5. 妥善保存 `proxy_pool.converted.json`，回滚时要用；删除 `proxy_pool.json`。
   两个文件都含有明文密码，不要提交到 Git。
6. 删除 `PROXY_POOL_JSON` secret。
7. 运行 `TestIngestion`。生成配置的步骤必须输出
   `from the coordinator roster`，且代理数量正确。

### 22.5 回滚

把 `PROXY_POOL_JSON` secret 重新设为 `proxy_pool.converted.json` 的内容，下一次运行就会使用它。
secret 必须是标准 JSON：如果填入 `config.py` 中的 Python 列表，需要代理的任务会失败。

### 22.6 故障排查

| 消息 | 原因和处理 |
|---|---|
| `PROXY_COORDINATOR_URL must start with https://` | token 只通过 HTTPS 发送，明文 HTTP 仅限 `localhost` |
| `the coordinator answered HTTP 401` | GitHub 与 Worker 的 `PROXY_COORDINATOR_TOKEN` 不一致 |
| `the coordinator answered HTTP 405` | Worker 版本早于此功能，请重新部署 |
| `the coordinator answered HTTP 503 after 3 attempts` | `PROXY_POOL_ENCRYPTION_KEY` 缺失或已更换。dashboard 会显示需要重新录入的条目 |
| `the coordinator roster is empty` | 添加代理，或把 `PROXY_POOL_JSON` 设为 `[]` 以不使用代理 |
