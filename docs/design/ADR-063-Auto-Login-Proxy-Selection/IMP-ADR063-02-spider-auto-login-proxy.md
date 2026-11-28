# Spider Automatic Login-Proxy Selection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When `LOGIN_PROXY_NAME` is empty, `LoginCoordinator` picks the login proxy itself from the Worker's `last_success_proxy` and `login_blocked`, bounded to 3 proxies per process, and emails once when every proxy is blocked.

**Architecture:** A pure classifier turns a failed login into a reason; `attempt_login_refresh` stores it on the runtime. A process-wide ledger carries the attempt counters across runtimes. `LoginCoordinator` gets one candidate order and one lease per candidate in auto mode, and keeps today's behaviour when the pin is set.

**Tech Stack:** Python 3.13, pytest, `unittest.mock`.

**Spec:** [ADR-063](ADR-063-auto-login-proxy-selection.md) D1, D5 to D10. Depends on the Worker half, [IMP-ADR063-01](IMP-ADR063-01-worker-login-block-state.md), being deployed first (D10 covers the gap).

## Global Constraints

- Auto mode is exactly `not LOGIN_PROXY_NAME`. With the pin set, candidate order, blocks and the process limit never restrict the pinned proxy, but it still reports `cf_challenge`.
- `LOGIN_PROXY_CANDIDATE_LIMIT = 3`, hard-coded in `javdb/spider/fetch/login_coordinator.py`.
- Per-candidate lease `ttl_ms` is `300_000` (`_DO_LEASE_TTL_MS`, up from `60_000`).
- `LOGIN_LEASE_DEADLINE_SEC = 240` seconds after the lease request: `login_with_retry` starts no new attempt after the deadline and `login_javdb` sends no signin POST after it; both fail with reason `other`. A request already in flight is not cut short (each is capped by its own timeout), so the 60 s between 240 s and the 300 s TTL absorbs it. The slow fixed-page verification after the POST is not bounded (ADR-063 D8).
- Reason strings are exactly `"cf_challenge"`, `"get_challenge"`, `"transport"`, `"captcha"`, `"other"`.
- A block is reported only for a login POST still answered with `cf-mitigated=challenge` after the `cf_clearance` retry. Nothing else reports `reason`.
- Fail open: an unreachable or old Worker means no blocks and no known last-success proxy; the 3-proxy limit still applies.
- Never log or email the cookie, the password or `PROXY_COORDINATOR_TOKEN`.
- Imports use canonical `javdb.*` paths. Docs are updated in en and zh together.
- Import `send_email` lazily inside the alert method: importing the email package sets up logging.

## Review Focus

- The pinned proxy is challenged while others are blocked: it is still tried, and it still reports `cf_challenge`.
- Every proxy blocked and a login page waiting: one `report_all_blocked` call, no login attempt, task fails as login-exhausted; email only when the response says `first`.
- The Worker returns `first: true` but SMTP fails: logged, returns normally, the run continues.
- A peer publishes a newer cookie while this process waits for its lease: the cookie is adopted and no signin POST is sent.
- Backfill builds a fresh runtime per 50-movie chunk: the 3-proxy limit and per-proxy counts still hold across chunks.
- Dry run (`--dry-run` or `dry_run` backfill): no all-blocked alert.

---

### Task 1: Client fields, `reason`, `report_all_blocked`

**Files:**
- Modify: `javdb/proxy/coordinator/login_state_client.py`
- Test: `tests/unit/test_login_state_client.py`

**Interfaces:**
- Produces:
  - `LoginStateGetResult.last_success_proxy: Optional[str] = None` and `LoginStateGetResult.login_blocked: Mapping[str, int]` (default empty). Both parse missing keys as `None` and `{}`.
  - `LoginStateClient.record_attempt(self, holder_id: str, proxy_name: str, outcome: str, reason: Optional[str] = None) -> RecordAttemptResult`; `reason` is added to the body only when not `None`.
  - `@dataclass(frozen=True) class ReportAllBlockedResult: all_blocked: bool; first: bool; blocked_until_ms: int; server_time_ms: int`
  - `LoginStateClient.report_all_blocked(self, holder_id: str, proxies: Sequence[str]) -> ReportAllBlockedResult`, posting to `/login_state/report_all_blocked`.
- Consumes: nothing.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_login_state_client.py`, following the file's existing request-mocking style:
  - `test_get_state_parses_new_fields` and `test_get_state_defaults_when_worker_is_old`.
  - `test_record_attempt_sends_reason_only_when_given`: the body has `reason` for `"cf_challenge"` and no `reason` key otherwise.
  - `test_record_attempt_rejects_unknown_reason`: raises `LoginStateUnavailable` for `"bogus"`.
  - `test_report_all_blocked_parses_response` and `test_report_all_blocked_rejects_empty_list`.
  - `test_report_all_blocked_malformed_response_raises_unavailable`.
- [ ] **Step 2: Run to verify they fail:** `pytest tests/unit/test_login_state_client.py -v`.
- [ ] **Step 3: Implement** the dataclass changes and the two methods. Reuse `_do_request`, `_extract_server_time_ms` and the existing malformed-response pattern.
- [ ] **Step 4: Run to verify they pass:** `pytest tests/unit/test_login_state_client.py -v`.
- [ ] **Step 5: Commit** `feat(login): client support for last_success_proxy, login_blocked and report_all_blocked`.

### Task 2: Failure classification

**Files:**
- Modify: `javdb/spider/auth/login.py` (`login_with_retry`, new helpers)
- Modify: `javdb/spider/fetch/session.py` (`attempt_login_refresh`)
- Modify: `javdb/spider/runtime/context.py` (`LoginRunState.last_login_failure_reason`)
- Test: `tests/unit/test_login_failure_classification.py` (new)

**Interfaces:**
- Produces:
  - `javdb/spider/auth/login.py`: `def classify_login_failure(message: str | None, *, clearance_used: bool) -> str` returning one of the Global Constraints reasons, and `def last_login_failure_reason() -> str | None`, a thread-local set by `login_with_retry` on every return (`None` on success).
  - `LoginRunState.last_login_failure_reason: Optional[str] = None`, set by `attempt_login_refresh` right after `login_with_retry` returns.
  - `login_with_retry(username, password, max_retries=None, proxies=None, deadline: float | None = None)`: `deadline` is a `time.monotonic()` value; once it has passed, no new attempt starts. `attempt_login_refresh` gains the same optional `deadline` keyword and forwards it.
- Consumes: nothing.

- [ ] **Step 1: Write the failing tests** (`tests/unit/test_login_failure_classification.py`):
  - `cf_challenge` for `"Cloudflare challenge detected during login POST (HTTP 403, cf-mitigated=challenge). ..."` with `clearance_used=True`.
  - `other` for the same message with `clearance_used=False` (no clearance retry happened, so no block).
  - `other` for a POST 403 with `cf-mitigated=none` and `clearance_used=True`.
  - `get_challenge` for `"Blocked by Cloudflare (HTTP 403). CF bypass warmup and cache refresh both failed."` and for `"Cloudflare challenge detected (HTTP 403). CF bypass warmup failed or service unavailable."`.
  - `transport` for `"Network error: ..."`.
  - `captcha` for a message containing `captcha`; `other` for `"Login failed: Unrecognised sign-in response (HTTP 422) ..."` and for `None`.
  - Integration through `login_with_retry` with `login_javdb` and `_fetch_cf_clearance` patched: a challenged POST, then a challenged POST again with clearance, ends with `last_login_failure_reason() == "cf_challenge"`; a challenged POST whose clearance fetch returns `None` ends with `"other"`; a success ends with `None`.
  - `attempt_login_refresh` copies the reason onto the runtime's `LoginRunState` (patch `login_with_retry`).
  - `test_deadline_stops_new_attempts`: with `deadline` already in the past, `login_javdb` is never called, the result is a failure and `last_login_failure_reason() == "other"`.
  - `test_deadline_in_the_future_does_not_change_behaviour`: a successful first attempt returns normally.
- [ ] **Step 2: Run to verify they fail:** `pytest tests/unit/test_login_failure_classification.py -v`.
- [ ] **Step 3: Implement** the classifier as a pure function and have `login_with_retry` track whether the last attempt sent `cf_cookies`; set the thread-local in a single `finally`-style exit so every return path writes it. `attempt_login_refresh` reads it immediately after the call, in the same thread.
- [ ] **Step 4: Run to verify they pass**, plus `pytest tests/unit/test_login*.py -q`.
- [ ] **Step 5: Commit** `feat(login): classify login failures for proxy blocking`.

### Task 3: Process-wide login ledger

**Files:**
- Create: `javdb/spider/runtime/login_ledger.py`
- Modify: `javdb/spider/runtime/context.py` (`LoginRunState`)
- Modify: `tests/conftest.py` (autouse reset)
- Test: `tests/unit/test_login_ledger.py` (new)

**Interfaces:**
- Produces:
  - `class ProcessLoginLedger` with `attempts_per_proxy: dict[str, int]`, `total_attempts: int`, `candidates_tried: set[str]`, `lock: threading.Lock`, and `reset(self) -> None`.
  - `PROCESS_LOGIN_LEDGER: ProcessLoginLedger` (module singleton).
  - `LoginRunState.login_attempts_per_proxy` and `LoginRunState.login_budget_deducted_proxies` are the ledger's own objects; `LoginRunState.login_total_attempts` becomes a property reading and writing `PROCESS_LOGIN_LEDGER.total_attempts`. Field names and `+=` call sites stay unchanged.
- Consumes: nothing.

- [ ] **Step 1: Write the failing tests**:
  - `test_two_runtimes_share_attempt_counts`: two `LoginRunState()` instances see each other's `login_attempts_per_proxy["P1"]` and `login_total_attempts`.
  - `test_reset_clears_everything`.
  - `test_total_attempts_setter_writes_through`.
  - `test_candidates_tried_is_shared`.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** the ledger and the delegation. Add an autouse fixture in `tests/conftest.py` that calls `PROCESS_LOGIN_LEDGER.reset()` before each test, so existing tests that build a fresh `LoginRunState` still start from zero. `login_total_budget` stays a per-runtime field.
- [ ] **Step 4: Run** `pytest tests/unit -q -k "login or runtime_state or fetch_engine"`. Expected: PASS with no new failures against the baseline.
- [ ] **Step 5: Commit** `feat(login): carry login attempt counters across runtimes in one process`.

### Task 4: Candidate order and block check

**Files:**
- Modify: `javdb/spider/fetch/login_coordinator.py` (`_login_candidates`, `_may_log_in`, new `_login_directory`, `_candidate_order`, constant `LOGIN_PROXY_CANDIDATE_LIMIT`)
- Test: `tests/unit/test_login_coordinator_auto_select.py` (new, reusing the fake workers from `tests/unit/test_login_coordinator_park.py`)

**Interfaces:**
- Produces:
  - `LOGIN_PROXY_CANDIDATE_LIMIT = 3`
  - `LoginCoordinator._login_directory(self) -> LoginStateGetResult | None`: one `get_state()` call, `None` when the client is absent or raises `LoginStateUnavailable`.
  - `LoginCoordinator._candidate_order(self, exclude: set) -> list`: auto-mode ordering of the workers `_login_candidates` allows. Pin mode returns the pinned worker only.
  - `_may_log_in(worker)` also refuses a proxy blocked in the last `_login_directory()` result and, in auto mode, a proxy outside `PROCESS_LOGIN_LEDGER.candidates_tried` once that set holds `LOGIN_PROXY_CANDIDATE_LIMIT` entries.
- Consumes: Task 1's `LoginStateGetResult` fields; Task 3's ledger.

- [ ] **Step 1: Write the failing tests**:
  - `test_last_success_proxy_goes_first`.
  - `test_blocked_proxy_is_skipped` and `test_expired_block_is_not_applied` (use `server_time_ms` from the result).
  - `test_rest_sorted_by_health_score_when_signal_configured` and `test_rest_keeps_pool_order_without_signal`.
  - `test_exited_and_banned_workers_stay_excluded`.
  - `test_process_limit_stops_a_fourth_distinct_proxy` and `test_limit_does_not_apply_to_an_already_tried_proxy`.
  - `test_pin_mode_ignores_blocks_and_limit`.
  - `test_fail_open_when_directory_unavailable`: no blocks, pool order, limit still enforced.
- [ ] **Step 2: Run to verify they fail:** `pytest tests/unit/test_login_coordinator_auto_select.py -v`.
- [ ] **Step 3: Implement.** Fetch the directory once per decision and cache it on the instance for the duration of one `handle_login_required` call (clear it on entry). `_candidate_order` puts `last_success_proxy` first when it is an eligible worker, then the rest by `runtime.services.proxy_selection_signal.score_for(name)` descending when the signal exists, treating `None` as the lowest score, else pool order. Route the sweep (`_find_and_login_next_worker`), the own-proxy login and the stale-switch retry through `_candidate_order` and `_may_log_in`.
- [ ] **Step 4: Run to verify they pass**, plus `pytest tests/unit/test_login_coordinator_park.py -q`.
- [ ] **Step 5: Commit** `feat(login): automatic candidate order and block check in LoginCoordinator`.

### Task 5: Per-candidate lease, adopt, record-before-release

**Files:**
- Modify: `javdb/spider/fetch/login_coordinator.py` (`_DO_LEASE_TTL_MS`, `_login_and_verify_with_lease`, `_find_and_login_next_worker_with_lease`, `_find_and_login_next_worker`, `_record_login_attempt`)
- Test: `tests/unit/test_login_coordinator_auto_select.py`, `tests/unit/test_login_coordinator_park.py` (update for the 300 s TTL and the per-candidate records)

**Interfaces:**
- Produces: `_record_login_attempt(self, proxy_name: str, outcome: str, reason: str | None = None) -> None`. In auto mode, `_find_and_login_next_worker_with_lease` loops over `_candidate_order`, taking one lease per candidate (`target_proxy_name` is that candidate, `ttl_ms=300_000`), and passes each login a `deadline` of 240 s after its lease (`_login_and_verify` gains an optional `deadline` argument that it forwards through `_do_login_for_proxy` to `attempt_login_refresh`).
- Consumes: Task 1's `record_attempt(..., reason)`; Task 2's `login_ctx.last_login_failure_reason`; Task 4's order and block check.

- [ ] **Step 1: Write the failing tests** (fake client recording the call order):
  - `test_one_lease_per_candidate_with_300s_ttl`.
  - `test_login_gets_a_deadline_240s_after_the_lease`: the coordinator passes `attempt_login_refresh` a `deadline` equal to the lease-acquire time (`time.monotonic()`) plus 240 s.
  - `test_cf_challenge_records_reason_and_moves_on_without_another_post`.
  - `test_get_challenge_moves_on_without_a_block_reason` and `test_transport_error_moves_on_without_a_block_reason`.
  - `test_captcha_failure_stays_on_the_same_proxy_within_limits`.
  - `test_record_attempt_is_sent_before_release_lease`.
  - `test_newer_cookie_after_lease_is_adopted_not_logged_in`: after `acquire_lease`, `get_state()` returns a higher `version` with a cookie; no `attempt_login_refresh` call, the cookie reaches the worker handler and the lease is released.
  - `test_candidate_blocked_after_lease_is_skipped`.
  - `test_no_combined_sweep_failure_record`: a failed sweep sends one `failure` per candidate, none for a hint proxy that was not tried.
  - `test_sweep_with_no_eligible_proxy_takes_no_lease_and_records_nothing` (existing BFR-053 rule).
  - `test_pin_mode_keeps_single_lease_and_still_reports_cf_challenge`.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.** After each successful `acquire_lease`, call `get_state()`: adopt when `version` exceeds the local `current_login_state_version` and a cookie is present (reuse the adoption path the poller uses), skip when the candidate is now blocked. Call `_record_login_attempt` with `reason=login_ctx.last_login_failure_reason` only when that reason is `"cf_challenge"`, and call it before `_release_login_lease`. Add the proxy to `PROCESS_LOGIN_LEDGER.candidates_tried` when its login attempt starts.
- [ ] **Step 4: Run** `pytest tests/unit -q -k "login_coordinator or fetch_engine or login_state"`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(login): one lease per candidate with record-before-release`.

### Task 6: All-blocked alert and workflow SMTP

**Files:**
- Modify: `javdb/spider/fetch/login_coordinator.py` (new `_alert_all_blocked`, call site)
- Modify: `.github/workflows/BackfillTorrentQuality.yml`, `.github/workflows/SubscriptionMonitor.yml`, `.github/workflows/TestIngestion.yml`
- Test: `tests/unit/test_login_coordinator_auto_select.py`, `tests/unit/test_workflow_smtp_mapping.py` (new)

**Interfaces:**
- Produces: `LoginCoordinator._alert_all_blocked(self, directory: LoginStateGetResult) -> None`, called when a login page is waiting in auto mode and every pool proxy has a live block. It calls `report_all_blocked`, and when `first` is true sends the email through `javdb.integrations.notify.email.send_email(subject, body)`.
- Consumes: Task 1's `report_all_blocked`; Task 4's directory.

- [ ] **Step 1: Write the failing tests**:
  - `test_all_blocked_in_auto_mode_reports_once_and_emails_when_first`: the body lists each proxy with its `blocked_until` in UTC and the run URL built from `GITHUB_SERVER_URL`, `GITHUB_REPOSITORY`, `GITHUB_RUN_ID` (no cookie, no password).
  - `test_not_first_sends_no_email`.
  - `test_send_email_failure_is_logged_and_the_run_continues`.
  - `test_pin_mode_never_alerts`, `test_dry_run_never_alerts`, `test_unreachable_directory_never_alerts`, `test_budget_exhaustion_never_alerts`.
  - `test_all_blocked_attempts_no_login_and_fails_the_task_as_login_exhausted`.
  - `test_workflow_smtp_mapping`: parse the three workflow files and assert each maps `VAR_SMTP_SERVER`, `VAR_SMTP_PORT`, `VAR_SMTP_USER`, `VAR_SMTP_PASSWORD`, `VAR_EMAIL_FROM` and `VAR_EMAIL_TO` in the step that runs the spider, using the same expressions as `DailyIngestion.yml` (lines 264 to 268).
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** the method with a lazy `send_email` import and a broad `except Exception` around the report and the send, logging at WARNING. Copy the six mappings into the three workflows. Determine "dry run" from the same flag the coordinator's owner already passes; if none reaches `LoginCoordinator`, add one constructor argument `dry_run: bool = False` and thread it from the three call sites.
- [ ] **Step 4: Run** `pytest tests/unit -q -k "login or workflow"`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(login): one alert email per blocked episode and SMTP in backfill, subscription and test workflows`.

### Task 7: Docs, config and rollout

**Files:**
- Modify: `config.py.example`, `docs/handbook/en/self-hoster/javdb-login.md`, `docs/handbook/zh/self-hoster/javdb-login.md`, `docs/handbook/en/self-hoster/github-actions-setup.md`, `docs/handbook/zh/self-hoster/github-actions-setup.md`, `docs/handbook/en/self-hoster/proxy-coordinator.md`, `docs/handbook/zh/self-hoster/proxy-coordinator.md`, `CONTEXT.md`
- Modify: the ADR (`Status`, `Related Implementation Plans`, Status Log) in both languages, and the BFR-053 follow-ups it closes.

**Interfaces:** none.

- [ ] **Step 1: Update the docs.** `LOGIN_PROXY_NAME` becomes an override: empty means automatic, set means a hard pin. Describe `last_success_proxy`, `login_blocked`, `LOGIN_PROXY_BLOCK_TTL_SEC` (Worker `wrangler.toml`), the 3-proxy limit, the all-blocked email and the SMTP requirement. Add the term "login-blocked proxy" to `CONTEXT.md`. Keep en and zh in step.
- [ ] **Step 2: Mark the ADR** `Accepted`, list both IMPs, add a Status Log line, and tick or link BFR-053's per-process budget and lease TTL follow-ups (en and zh).
- [ ] **Step 3: Run** `pytest tests/unit -q` (expect only the failures already present on `main`) and `pytest tests/smoke -q`.
- [ ] **Step 4: Commit** `docs(login): automatic login-proxy selection`.
- [ ] **Step 5 (owner, after merge, rollout order): ** 1) confirm the Worker is deployed (IMP-ADR063-01 Task 4); 2) merge this PR with `LOGIN_PROXY_NAME` still set to `Milan-ARM1`; 3) after a pinned run has published, `GET /login_state` shows `last_success_proxy`; 4) clear the GitHub variable `LOGIN_PROXY_NAME`; 5) dispatch one `BackfillTorrentQuality` batch and check there is no signin POST beyond one adoption or one login.
