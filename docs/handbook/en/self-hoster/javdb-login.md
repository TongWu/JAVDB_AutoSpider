# JavDB Login

The system includes automatic login to maintain session cookies for custom URL scraping (actors, tags, etc.).

## Why You Need This

When scraping custom URLs with `--url`, JavDB requires a valid session cookie. Without one, you'll hit age verification or login walls. Auto login handles:
- Logging into JavDB
- Age verification
- Session cookie extraction and update
- Captcha solving (AI vision model via an OpenAI-compatible API)

## Quick Start

### 1. Configure Credentials

```python
# In config.py
JAVDB_USERNAME = 'your_email@example.com'
JAVDB_PASSWORD = 'your_password'

# Required for automatic captcha solving (login is non-interactive)
GPT_API_URL = 'https://api.gpt.ge/v1/chat/completions'  # OpenAI-compatible endpoint
GPT_API_KEY = ''   # Your API key
```

### 2. Run Login

```bash
python3 -m apps.cli.login
```

The script will:
1. Fetch the login page and handle age verification
2. Download the captcha image and solve it with the configured AI vision model
3. Log in and extract the session cookie (retrying on wrong captchas)
4. Update `JAVDB_SESSION_COOKIE` in `config.py`

### 3. Use Custom URLs

```bash
python3 -m apps.cli.spider --url "https://javdb.com/actors/RdEb4"
python3 -m apps.cli.pipeline --url "https://javdb.com/actors/RdEb4"
```

## Captcha Handling

JavDB shows a distorted 5-letter image captcha on the login form. The script
solves it automatically, preferring a local OCR model (`ddddocr`) and falling
back to an OpenAI-compatible vision model (`GPT_API_URL` + `GPT_API_KEY`).
There is no manual-entry fallback. `GPT_API_URL` + `GPT_API_KEY` must still be
configured, because they gate the login feature.

### How it works

1. The script downloads the captcha image from the login page.
2. **Local OCR (if `ddddocr` is installed):** two ddddocr models read the
   image. If they agree on 5 letters, that answer is used. Otherwise the
   script fetches a new image (a cheap GET that does not count as a login
   attempt), up to 20 times. On the last image it settles for any 5-letter
   reading.
3. **AI fallback:** if `ddddocr` is not installed, or gives no 5-letter answer,
   the image goes to the configured model (`CAPTCHA_MODEL`). The reply is
   sanitized: code fences, quotes and whitespace are stripped, then it is
   lowercased.
4. The answer is submitted. A wrong captcha is retried with a fresh image up
   to `LOGIN_MAX_RETRIES` times.

### Local OCR (ddddocr)

```bash
pip install -r requirements-captcha.txt
```

- The GitHub Actions spider jobs install it automatically.
- It is kept out of `requirements.txt` because it is large: onnxruntime +
  opencv, about 190MB to download and 400MB installed.
- It is cheap to run: about 20ms per image (both models) on one CPU core, with about 140MB
  peak memory.
- In a live 2026-11 test (fake account, so only the captcha was judged), each
  login attempt was correct 12 of 15 times (about 80%). When both models
  agreed, the answer was correct 12 of 14 times.

### Why retries matter

With the AI solver alone, single-shot accuracy is low (~25% for the best
models in a 720-attempt benchmark; local OCR raises it to ~80%), so the script
relies on retries:
overall success `= 1 - (1 - p)^n`. At `p≈0.25`, 8 retries lifts login success
to roughly 90%. If logins often fail, raise `LOGIN_MAX_RETRIES`.

### Model selection

`CAPTCHA_MODEL` accepts any vision-capable model your endpoint exposes.
Benchmarked options (accuracy statistically tied within the top tier):

> Models whose name starts with `qwen3` are sent `enable_thinking: false` (as a top-level
> field, which the Aliyun-compatible gateways accept), because Qwen3.x models otherwise
> spend ~600 hidden output tokens on a 4-character answer. The parameter goes to whatever
> endpoint is configured, so an endpoint that rejects it needs a non-`qwen3` model name.
> Other models, including the default `qwen-vl-ocr`, do not receive it.

| Model | Single-shot acc | Notes |
|---|---|---|
| `qwen-vl-ocr` (default) | ~25% | Fastest + cheapest, clean output |
| `gpt-4o` | ~28% | Highest, but sometimes wraps output in code fences |
| `gpt-4o-mini` | ~19% | Cheaper, lower accuracy |

> **Reasoning models** (e.g. `gpt-5-mini-high`) work but are slower and no more
> accurate. They consume hundreds of hidden tokens before answering, so
> `CAPTCHA_MAX_TOKENS` must stay high (≥2000) or they return an empty answer
> with `finish_reason=length`. This is why the default is 2000, not 50.

## Configuration

```python
# Required
JAVDB_USERNAME = 'your_email@example.com'
JAVDB_PASSWORD = 'your_password'

# Auto-updated by login script
JAVDB_SESSION_COOKIE = ''

# GPT captcha solving (required for automatic login)
GPT_API_URL = ''
GPT_API_KEY = ''

# Captcha solver tuning (optional — sensible defaults shown)
CAPTCHA_MODEL = 'qwen-vl-ocr'   # any vision model your endpoint exposes
CAPTCHA_MAX_TOKENS = 2000       # keep >=2000 for reasoning models
LOGIN_MAX_RETRIES = 8           # retries per login (single-shot acc is low)

# Login policy (advanced)
LOGIN_ATTEMPTS_PER_PROXY_LIMIT = 3
LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH = 2
LOGIN_VERIFICATION_URLS = []  # URLs to verify session validity
```

## When to Re-run

Re-run `python3 -m apps.cli.login` when:
- Session cookie expires (usually after days/weeks)
- Spider shows "No movie list found" on valid URLs
- Age verification or login errors appear
- Before using `--url` for the first time

## Automation

### Cron Job (Linux/Mac)

```bash
# Refresh cookie every 7 days
0 0 */7 * * cd ~/JAVDB_AutoSpider_CICD && python3 -m apps.cli.login >> logs/javdb_login.log 2>&1
```

### GitHub Actions

The `DailyIngestion.yml` and `AdHocIngestion.yml` workflows have no separate login step. The spider logs in on demand when a page hits the login wall, and shares the cookie with other runners through the Proxy Coordinator (see below).

## Sharing Login With CI Runners

GitHub Actions runners share a session cookie through the Proxy Coordinator's
`GlobalLoginState` Durable Object: the first runner to log in publishes its
cookie, and every other runner adopts it and skips its own login. That cache is
only filled by a **successful** login — when Cloudflare blocks the CI login
(captcha rejected, HTTP 403 on the POST), nothing is published and every run
re-logins from scratch.

To break that deadlock, run `python3 -m apps.cli.login` locally — where you can use an
unflagged IP and solve the captcha — and it will publish the resulting cookie
to the coordinator on success. Subsequent CI runs then adopt it and skip login.

This requires the coordinator to be configured (the same values the spider
uses):

```python
# In config.py
PROXY_COORDINATOR_URL = 'https://proxy-coordinator.<account>.workers.dev'
PROXY_COORDINATOR_TOKEN = 'your_shared_secret'
```

For the published cookie to bind to a CI worker, log in through a proxy that
also exists in the runners' `PROXY_POOL` — setting `LOGIN_PROXY_NAME` to a
pooled proxy does this. When the coordinator is unset or unreachable, the
publish step is silently skipped; the local cookie and `config.py` update still
succeed.

During a parallel spider or backfill run, `LOGIN_PROXY_NAME` is a hard pin: only
that proxy may log in. When it is banned, out of the pool or out of login
attempts, login-required pages fail for the run instead of other proxies trying
to log in, because Cloudflare penalises every IP that repeats the signin POST
([BFR-053](../../../design/BFR-053-Login-Storm-Unsent-Session-Cookie/BFR-053-login-storm-unsent-session-cookie.md)).

Leave it empty for automatic selection
([ADR-063](../../../design/ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.md)):

- The proxy that logged in last (`last_success_proxy` on the coordinator) is
  tried first, then the others by health score or pool order.
- A proxy whose signin POST is still challenged by Cloudflare after the
  `cf_clearance` retry is marked login-blocked for 24 hours
  (`LOGIN_PROXY_BLOCK_TTL_SEC` in the Worker's `wrangler.toml`). Every runner
  skips it until then.
- At most 3 distinct proxies try to log in per process; a login that has not
  finished 240 s after its coordinator lease stops starting new attempts.
- When every proxy in `PROXY_POOL` is blocked, one alert email goes out per
  blocked window. The run needs the `SMTP_*`, `EMAIL_FROM` and `EMAIL_TO`
  settings for that. A dry run never sends it, and neither does a run whose login
  budget is already spent.
- The Worker must be deployed first; against an older Worker the spider still
  works but never learns about blocks.

### Sharing the session across proxies

With `SHARE_LOGIN_SESSION = True` (the default), every parallel detail worker
sends the current login session's cookie, so all of them get logged-in detail
pages.

- Only direct detail-page requests carry it. Index pages and the CF bypass
  service are unchanged.
- Logging in is unchanged: only the login proxy logs in. A login wall seen by
  another worker is still handed to the worker that owns the login, which alone
  can declare the session stale.
- After a re-login, the other workers use the new cookie from their next request.
- One session was tested across 14 proxies at the daily pace on 2026-12-24. All
  402 requests came back logged in. Sharing over several days is not proven yet.

If sessions start expiring much sooner, or bans and challenges rise, turn it off:
set the repository variable `SHARE_LOGIN_SESSION` to `False` (GitHub Actions), or
`SHARE_LOGIN_SESSION = False` in `config.py`. The next run picks it up.

## Manual Cookie Extraction

If auto login fails, extract the cookie manually:

1. Open JavDB in your browser and log in
2. Open DevTools → Application → Cookies
3. Copy the `_jdb_session` cookie value
4. Set it in `config.py`:
   ```python
   JAVDB_SESSION_COOKIE = 'your_session_cookie_here'
   ```

## Troubleshooting

**Login failed — incorrect captcha:**
- Captcha is case-sensitive
- Try again for a new captcha
- Consider configuring GPT-based solving

**Login failed — invalid credentials:**
- Verify username/password in `config.py`
- Test credentials in browser first

**Session cookie not working:**
- Verify cookie was updated in `config.py`
- Use the same proxy/network for login and spider
- Try logging in again

**Ad-hoc run (`--url`) fails with `ADHOC SPIDER FAILED`:**
- The spider could not refresh the login for an index page, so it stopped with exit code 1 instead of writing a partial or empty CSV. This applies to both sequential and parallel (proxy pool) mode.
- In parallel (proxy pool) mode only, it also stops early when the cross-runner login cooldown is active and no other runner is logging in.
- Refresh the session (`python3 -m apps.cli.login`) or fix the captcha solver, then re-run.
