# CICD Proxy Pool Fetch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Status:** Implemented; Task 5 (switch over) is open

**Goal:** Let the workflows take `PROXY_POOL` from the coordinator when the `PROXY_POOL_JSON` secret is absent.

**Architecture:** `javdb/infra/config_generator.py` gains a `--proxy-pool required|optional` flag. With it, the generator resolves the pool (secret first, then `GET /proxy_pool`), registers log masks, and writes `PROXY_POOL` into `config.py` as before. Everything that reads `PROXY_POOL` stays unchanged.

**Tech Stack:** Python standard library, GitHub Actions YAML, pytest.

**Spec:** [ADR-065](ADR-065-coordinator-proxy-roster.md) D8 to D12. Phase 1 is [IMP-ADR065-01](IMP-ADR065-01-worker-proxy-roster.md).

**Repository:** this one. Merging before the Worker is deployed is safe while the secret exists.

## Global Constraints

- `config_generator.py` stays standard-library only; the setup jobs have no virtual environment.
- Without `--proxy-pool`, output and network behaviour are exactly as today.
- Precedence: a non-empty `PROXY_POOL_JSON` wins; an explicit `[]` means no proxies and no fetch; no coordinator URL means no fetch and today's empty pool.
- 3 attempts, 10-second timeout each, waits of 1 and 2 seconds.
- No message contains a URL, host, username, password or token.
- `required`: DailyIngestion, AdHocIngestion, TestIngestion, SubscriptionMonitor, BackfillTorrentQuality, Migration, IndexProbe, SiteContractSentinel, CFBypassProbe, ProxyLoginProbe, ProxyUnban. `optional`: QBFileFilter, RollbackD1, StaleSessionCleanup.

## Review Focus

- `PROXY_POOL_JSON` is present but not valid JSON: with `required`, the job fails and names the secret. Today it silently becomes an empty pool. (Task 1)
- A password with `%`: a GitHub workflow command decodes `%25`, so `%` must be sent as `%25` or the mask does not match. (Task 2)
- The masked config printout runs before the masks are registered: masks must come first. (Task 2)
- `RcloneManager` has the coordinator variables but no pool: it must not start fetching. (Task 3)
- The coordinator answers `200` with something else, such as an HTML challenge page: treated as a failure, not an empty pool. (Task 1)

---

### Task 1: Resolve the pool in the config generator

**Files:**
- Modify: `javdb/infra/config_generator.py`
- Test: `tests/unit/test_config_generator_proxy_pool.py`

**Interfaces:**
- Produces:
  - `class ProxyPoolError(RuntimeError)`
  - `fetch_proxy_pool(url: str, token: str) -> list[dict]`: entries `{name, http, https}` in roster order; raises `ProxyPoolError`
  - `resolve_proxy_pool(mode: str) -> list`: `mode` is `"required"` or `"optional"`
  - `generate_config_content(github_actions_mode=False, proxy_pool: Optional[list] = None)`: a non-`None` value replaces the `PROXY_POOL` entry
  - `write_config(..., proxy_pool_mode: Optional[str] = None)`
  - CLI flag `--proxy-pool {required,optional}`

- [x] **Step 1: Write the failing tests** against a local `http.server` in a thread that records requests, with the retry sleep patched out:
  - `secret wins`: secret and coordinator both set; no request; the pool equals the secret.
  - `explicit [] does not fetch` and passes in `required` mode.
  - `no coordinator URL`: returns `[]` in both modes with a warning, no request.
  - `no flag`: `write_config` without `proxy_pool_mode` makes no request and gives the same content as before.
  - `fetch`: the request is `GET /proxy_pool` with `Authorization: Bearer <token>` and `User-Agent: javdb-do-client/1.0`. A trailing slash on the URL is handled. The written `config.py` has `PROXY_POOL` with exactly `name`, `http` and `https`, in order; `position` is dropped.
  - `retries`: `503, 503, 200` succeeds with 3 requests; `401` and `404` fail after 1.
  - `failures`, parametrised over connection refused, `503` three times, `401`, `404`, an HTML `200`, a body without `proxies`, an entry without `name` or `http`, an empty roster, a URL without a token, and invalid JSON in the secret: `required` makes `main()` return `1` and leaves an existing `config.py` untouched; `optional` returns `0`, writes `PROXY_POOL = []`, and prints a `::warning::` line.
  - `messages are safe`: for every failure, the output contains neither the token nor `hunter2` from the bodies.
  - `the empty-roster message mentions PROXY_POOL_JSON and []`.
  - `source line`: prints `Proxy pool: 2 proxies from PROXY_POOL_JSON` or `Proxy pool: 2 proxies from the coordinator roster`.
- [x] **Step 2: Run to verify they fail:** `python3 -m pytest tests/unit/test_config_generator_proxy_pool.py -q`.
- [x] **Step 3: Implement** with `urllib.request`. Retry on connection errors, timeouts, `429` and `5xx`. Do not follow redirects: `urllib` would send the `Authorization` header to the new host. Resolve the pool before opening the output file. `ProxyPoolError` messages give the HTTP status or a fixed reason only, never the response body.
- [x] **Step 4: Verify:** `python3 -m pytest tests/unit/test_config_generator_proxy_pool.py tests/unit/test_config_generator.py -q`. Expected: PASS.
- [x] **Step 5: Commit** `feat(infra): fetch the proxy pool from the coordinator roster`.

### Task 2: Log masks

**Files:**
- Modify: `javdb/infra/config_generator.py`, `.github/actions/restore-encrypted-config/action.yml`
- Test: `tests/unit/test_config_generator_proxy_pool.py`

**Interfaces:**
- Consumes: Task 1's `resolve_proxy_pool`.
- Produces: `emit_proxy_masks(pool: list) -> None`, and the CLI flag `--emit-masks`, which reads `PROXY_POOL` from the existing `--output` file, prints the masks and writes nothing.

- [x] **Step 1: Write the failing tests:**
  - `masks URL, host and password`, both as written and percent-decoded, for `http` and `https`, without duplicates. For `http://u:p%40ss@1.2.3.4:7890` the output includes `::add-mask::p%2540ss`, `::add-mask::p@ss` and `::add-mask::1.2.3.4`.
  - `outside GitHub Actions`: without `GITHUB_ACTIONS=true`, prints nothing.
  - `order`: in `write_config` output, every `::add-mask::` line comes before the config printout.
  - `--emit-masks`: prints masks for a given `config.py`, leaves the file byte-identical, and prints nothing for an empty pool.
  - `the restore action emits masks after decrypting`: parse `action.yml` and check the command comes after `openssl`.
- [x] **Step 2: Run to verify they fail.**
- [x] **Step 3: Implement.** Encode `%`, CR and LF for the workflow command. In the action, run `python3 -m apps.cli.ops.config_generator --emit-masks` after decryption.
- [x] **Step 4: Verify** as in Task 1, step 4. Then list the jobs that use the restore action and confirm each checks out the repository first, which a local action already requires.
- [x] **Step 5: Commit** `feat(ci): mask proxy addresses in every job that loads config`.

### Task 3: Workflow wiring

**Files:**
- Modify: the 14 workflows in Global Constraints
- Test: `tests/unit/test_workflow_proxy_pool_wiring.py`

**Interfaces:**
- Consumes: Task 1's CLI flag.

- [x] **Step 1: Write the failing test** with the step-walking pattern of `tests/unit/test_workflow_cf_bypass_wiring.py`, against a literal `{workflow: mode}` map of the 14 files:
  - every generator step with `VAR_PROXY_POOL_JSON` is in the map, passes `--proxy-pool <mode>`, and sets `VAR_PROXY_COORDINATOR_URL` and `VAR_PROXY_COORDINATOR_TOKEN`;
  - a generator step without `VAR_PROXY_POOL_JSON` never passes `--proxy-pool`;
  - every workflow in the map has at least one such step. QBFileFilter has two, and both are checked.
- [x] **Step 2: Run to verify it fails:** `python3 -m pytest tests/unit/test_workflow_proxy_pool_wiring.py -q`.
- [x] **Step 3: Edit the workflows.** Add the flag to each `run`. Add the two coordinator variables to IndexProbe, SiteContractSentinel, CFBypassProbe and ProxyLoginProbe. Leave the fallback notification config steps alone.
- [x] **Step 4: Check the side effect of D11:** with the coordinator variables set, those four commands must not register a runner, take a login lease or publish login state. Trace each entry point and record the finding in the commit message. If one does, stop and amend ADR-065 before continuing.
- [x] **Step 5: Verify:** `python3 -m pytest tests/unit/test_workflow_proxy_pool_wiring.py tests/unit/test_workflow_cf_bypass_wiring.py -q`. Check whether the CI test selector needs an entry for the new test (`scripts/ci/select_tests.py`).
- [x] **Step 6: Commit** `ci(proxy): let workflows read the coordinator proxy roster`.

### Task 4: Drift text, docs and vocabulary

**Files:**
- Modify: `javdb/spider/runtime/state.py` (the drift warning says "check PROXY_POOL_JSON across workflows, or whether the proxy roster changed between run starts")
- Modify, in both `docs/handbook/en/` and `docs/handbook/zh/`: `self-hoster/proxy-coordinator.md` (new section: roster, secrets, registration script, import, switch and rollback), `self-hoster/github-actions-setup.md`, `self-hoster/proxy-setup.md`, `developer/cli-reference.md` (Config Generator flags)
- Modify: `CONTEXT.md` (define `proxy_pool` as the proxy roster, 代理名册; stop calling `proxies_seen` a roster), ADR-004 `.md` and `.zh.md` (note: "URLs never reach the Worker" is superseded by ADR-065)

- [x] **Step 1: Make the changes.** Put the full explanation in `proxy-coordinator.md`; other pages link to it.
- [x] **Step 2: Verify:** run the unit and smoke suites in parallel shards, check that relative links resolve, and check that the changed `en` and `zh` files have the same number of headings.
- [x] **Step 3: Commit** `docs(proxy): document the coordinator proxy roster`.

### Task 5: Switch over (owner)

Needs the Worker deployed and this plan merged.

- [ ] **Step 1:** Import the pool, then compare names and order with the current pool (masked output is enough).
- [ ] **Step 2:** Run ProxyLoginProbe or TestIngestion with the secret still set. Expected log: `from PROXY_POOL_JSON`.
- [ ] **Step 3:** Delete the `PROXY_POOL_JSON` secret and run TestIngestion. Expected log: `from the coordinator roster`, with the same count, and no proxy address in any job log.
- [ ] **Step 4:** After the next successful DailyIngestion, set ADR-065 to Completed. To roll back at any point, restore the secret.
