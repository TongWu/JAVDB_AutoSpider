# JavDB 登录

系统包含自动登录功能，用于维护自定义 URL 抓取（演员、标签等）所需的会话 cookie。

## 为什么需要这个

使用 `--url` 抓取自定义 URL 时，JavDB 要求有效的会话 cookie。没有它，你会遇到年龄验证或登录拦截。自动登录处理以下事项：
- 登录 JavDB
- 年龄验证
- 会话 cookie 提取和更新
- 验证码识别（通过 OpenAI 兼容 API 的 AI 视觉模型）

## 快速开始

### 1. 配置凭据

```python
# 在 config.py 中
JAVDB_USERNAME = 'your_email@example.com'
JAVDB_PASSWORD = 'your_password'

# 自动识别验证码所必需（登录是非交互式的）
GPT_API_URL = 'https://api.gpt.ge/v1/chat/completions'  # OpenAI 兼容端点
GPT_API_KEY = ''   # 你的 API 密钥
```

### 2. 运行登录

```bash
python3 -m apps.cli.login
```

脚本将执行以下操作：
1. 获取登录页并处理年龄验证
2. 下载验证码图片并用配置的 AI 视觉模型识别
3. 登录并提取会话 cookie（验证码识别错误时会重试）
4. 在 `config.py` 中更新 `JAVDB_SESSION_COOKIE`

### 3. 使用自定义 URL

```bash
python3 -m apps.cli.spider --url "https://javdb.com/actors/RdEb4"
python3 -m apps.cli.pipeline --url "https://javdb.com/actors/RdEb4"
```

## 验证码处理

JavDB 在登录表单上显示一个扭曲的 5 位字母图片验证码。脚本会自动识别：优先用
本地 OCR 模型（`ddddocr`），失败时再交给 OpenAI 兼容的视觉模型
（`GPT_API_URL` + `GPT_API_KEY`）。**没有手动输入的回退方式。**
`GPT_API_URL` + `GPT_API_KEY` 仍然必须配置，因为登录功能是否启用由它们决定。

### 工作原理

1. 脚本从登录页下载验证码图片。
2. **本地 OCR（已安装 `ddddocr` 时）：** 用两个 ddddocr 模型识别图片。
   两者给出相同的 5 位字母时，直接采用这个答案。否则就换一张图重新识别，
   最多换 20 次。换图只是一次很轻的 GET 请求，不算登录尝试。到最后一张图时，
   只要任意一个模型读出 5 位字母就采用。
3. **AI 兜底：** 没有安装 `ddddocr`，或者它没给出 5 位答案时，把图片发给配置的
   模型（`CAPTCHA_MODEL`）。返回内容会先清洗：去掉代码块标记、引号和空白，
   再转成小写。
4. 提交答案。识别错误时会用新验证码重试，最多 `LOGIN_MAX_RETRIES` 次。

### 本地 OCR（ddddocr）

```bash
pip install -r requirements-captcha.txt
```

- GitHub Actions 的 spider job 会自动安装。
- 它没有放进 `requirements.txt`，因为体积较大：onnxruntime + opencv，
  下载约 190MB，安装后约 400MB。
- 运行开销很小：单核 CPU 上每张图约 20ms（两个模型合计），峰值内存约 140MB。
- 2026-11 的实测（用假账号，所以只判断验证码对不对）：每次登录尝试 15 次里
  对了 12 次（约 80%）。两个模型结果一致时，14 次里对了 12 次。

### 为什么需要重试

只用 AI 识别时，单次准确率很低（在一次 720 次的压测中，最好的模型也只有约
25%；本地 OCR 可提升到约 80%），因此脚本依赖重试：总成功率 `= 1 - (1 - p)^n`。当 `p≈0.25`
时，8 次重试可把登录成功率提升到约 90%。如果经常登录失败，调高
`LOGIN_MAX_RETRIES`。

### 模型选择

`CAPTCHA_MODEL` 接受你的端点提供的任意支持视觉的模型。已压测的选项（准确率在
第一梯队内统计上并无显著差异）：

> 名称以 `qwen3` 开头的模型会收到 `enable_thinking: false`（作为顶层字段，阿里云兼容网关接受），
> 因为 Qwen3.x 默认会为一个 4 字符的答案消耗约 600 个隐藏输出 token。该参数会发给所配置的任何端点，
> 所以不接受它的端点需要使用不以 `qwen3` 开头的模型名。其他模型（包括默认的 `qwen-vl-ocr`）不会收到该参数。

| 模型 | 单次准确率 | 说明 |
|---|---|---|
| `qwen-vl-ocr`（默认） | ~25% | 最快、最便宜，输出干净 |
| `gpt-4o` | ~28% | 最高，但有时会把输出包在代码块里 |
| `gpt-4o-mini` | ~19% | 更便宜，准确率更低 |

> **推理模型**（如 `gpt-5-mini-high`）可用，但更慢且准确率并不更高。它们在
> 输出答案前会消耗数百个隐藏 token，因此 `CAPTCHA_MAX_TOKENS` 必须保持较高
> （≥2000），否则会返回空答案且 `finish_reason=length`。这就是默认值为 2000
> 而非 50 的原因。

## 配置

```python
# 必需
JAVDB_USERNAME = 'your_email@example.com'
JAVDB_PASSWORD = 'your_password'

# 由登录脚本自动更新
JAVDB_SESSION_COOKIE = ''

# GPT 验证码识别（自动登录必需）
GPT_API_URL = ''
GPT_API_KEY = ''

# 验证码识别调优（可选——下面是合理的默认值）
CAPTCHA_MODEL = 'qwen-vl-ocr'   # 你的端点提供的任意视觉模型
CAPTCHA_MAX_TOKENS = 2000       # 推理模型需保持 >=2000
LOGIN_MAX_RETRIES = 8           # 每次登录的重试次数（单次准确率低）

# 登录策略（高级）
LOGIN_ATTEMPTS_PER_PROXY_LIMIT = 3
LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH = 2
LOGIN_VERIFICATION_URLS = []  # 用于验证会话有效性的 URL
```

## 何时重新运行

在以下情况下重新运行 `python3 -m apps.cli.login`：
- 会话 cookie 过期（通常在数天/数周后）
- 对有效 URL 爬虫显示 "No movie list found"
- 出现年龄验证或登录错误
- 首次使用 `--url` 之前

## 自动化

### 定时任务（Linux/Mac）

```bash
# 每 7 天刷新一次 cookie
0 0 */7 * * cd ~/JAVDB_AutoSpider_CICD && python3 -m apps.cli.login >> logs/javdb_login.log 2>&1
```

### GitHub Actions

`DailyIngestion.yml` 和 `AdHocIngestion.yml` 工作流没有单独的登录步骤。爬虫在页面遇到登录墙时按需登录，并通过 Proxy Coordinator 与其他 runner 共享 cookie（见下文）。

## 与 CI Runner 共享登录状态

GitHub Actions runner 通过 Proxy Coordinator 的 `GlobalLoginState` Durable
Object 共享会话 cookie：第一个登录成功的 runner 把 cookie 发布上去，其余
runner 直接采用并跳过自己的登录。该缓存**只能由一次成功的登录填充**——当
Cloudflare 拦住 CI 登录（验证码被拒、POST 返回 HTTP 403）时，没有任何东西被
发布，于是每次运行都从零重新登录。

要打破这个死循环，在本地运行 `python3 -m apps.cli.login`——本地可以用未被标记的 IP 并
解出验证码——登录成功后它会把 cookie 发布到协调器。之后的 CI 运行就能采用它
并跳过登录。

这需要先配置好协调器（与 spider 使用的是同一组值）：

```python
# In config.py
PROXY_COORDINATOR_URL = 'https://proxy-coordinator.<account>.workers.dev'
PROXY_COORDINATOR_TOKEN = 'your_shared_secret'
```

为让发布的 cookie 能绑定到某个 CI worker，请通过一个同样存在于 runner
`PROXY_POOL` 中的代理登录——把 `LOGIN_PROXY_NAME` 设为池中某个代理即可。当协
调器未配置或不可达时，发布步骤会被静默跳过；本地 cookie 与 `config.py` 更新
仍照常成功。

在并行爬虫或回填运行中，`LOGIN_PROXY_NAME` 是硬绑定：只有该代理可以登录。
它被封、不在池中或登录次数用尽时，本次运行中需要登录的页面直接失败，不会换其他代理去登录，
因为 Cloudflare 会惩罚每一个反复提交登录 POST 的 IP
（[BFR-053](../../../design/BFR-053-Login-Storm-Unsent-Session-Cookie/BFR-053-login-storm-unsent-session-cookie.zh.md)）。

留空则自动选择登录代理
（[ADR-063](../../../design/ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.zh.md)）：

- 先试上一次登录成功的代理（协调器上的 `last_success_proxy`），再按健康分数或池内顺序试其他代理。
- 登录 POST 在 `cf_clearance` 重试后仍被 Cloudflare 挑战的代理，会被标为“登录封锁”24 小时
  （Worker `wrangler.toml` 里的 `LOGIN_PROXY_BLOCK_TTL_SEC`）。所有 runner 在到期前都会跳过它。
- 每个进程最多让 3 个不同的代理尝试登录；一次登录在拿到协调器租约 240 秒后还没结束，就不再开始新的尝试。
- `PROXY_POOL` 里所有代理都被封锁时，每个封锁时段发一封告警邮件。这需要运行里有 `SMTP_*`、`EMAIL_FROM`、`EMAIL_TO`
  配置。干跑不会发，登录预算已用完的运行也不会发。
- 必须先部署 Worker；对着旧版 Worker，爬虫仍能运行，但看不到封锁信息。

### 在多个代理间共享会话

`SHARE_LOGIN_SESSION = True`（默认）时，所有并行详情页 worker 都会发送当前登录会话的
cookie，因此都能拿到已登录的详情页。

- 只有详情页的直连请求会带上它。索引页和 CF 绕过服务不变。
- 登录方式不变：只有登录代理会登录。其他 worker 遇到登录墙时，仍交给持有登录的
  worker 处理，也只有它能判定会话失效。
- 重新登录后，其他 worker 从下一个请求开始使用新 cookie。
- 2026-12-24 按每日节奏在 14 个代理上测试过同一个会话，402 个请求全部返回已登录页面。
  连续多天共享的效果尚未验证。

如果会话明显更快失效，或者封禁和挑战增多，就关掉它：把仓库变量
`SHARE_LOGIN_SESSION` 设为 `False`（GitHub Actions），或在 `config.py` 中设置
`SHARE_LOGIN_SESSION = False`。下一次运行生效。

## 手动提取 Cookie

如果自动登录失败，可以手动提取 cookie：

1. 在浏览器中打开 JavDB 并登录
2. 打开开发者工具 → Application → Cookies
3. 复制 `_jdb_session` cookie 值
4. 在 `config.py` 中设置：
   ```python
   JAVDB_SESSION_COOKIE = 'your_session_cookie_here'
   ```

## 故障排查

**登录失败 —— 验证码错误：**
- 验证码区分大小写
- 重试以获取新验证码
- 考虑配置基于 GPT 的识别

**登录失败 —— 凭据无效：**
- 确认 `config.py` 中的用户名/密码
- 先在浏览器中测试凭据

**会话 cookie 不工作：**
- 确认 cookie 已在 `config.py` 中更新
- 登录和爬虫使用相同的 proxy/网络
- 尝试重新登录

**临时运行（`--url`）以 `ADHOC SPIDER FAILED` 失败：**
- 爬虫无法为某个索引页刷新登录，因此以退出码 1 停止，而不是写出不完整或空的 CSV。顺序模式和并行（proxy pool）模式都是如此。
- 仅在并行（代理池）模式下：当跨 runner 登录冷却期生效且没有其他 runner 正在登录时，它也会提前停止。
- 刷新会话（`python3 -m apps.cli.login`）或修复验证码识别，然后重新运行。
