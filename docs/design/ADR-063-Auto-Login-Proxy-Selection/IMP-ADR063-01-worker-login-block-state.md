# Worker Login-Block State Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Teach the `GlobalLoginState` Durable Object to remember the last successful login proxy, keep a TTL'd list of login-blocked proxies, and report an all-blocked episode once.

**Architecture:** Additive fields on the existing single-key DO snapshot, one optional field on `record_attempt`, and one new route. Old clients and old snapshots keep working. The DO deduplicates the all-blocked alert in its own snapshot (`last_all_blocked_alert_until`, the latest `blocked_until` of the last alert) and then reuses `recordAndDispatch` for history and webhooks.

**Tech Stack:** TypeScript, Cloudflare Workers Durable Objects, vitest-pool-workers.

**Spec:** [ADR-063](ADR-063-auto-login-proxy-selection.md) D2, D3, D4, D9, D10 (Worker half). Phase 2 is [IMP-ADR063-02](IMP-ADR063-02-spider-auto-login-proxy.md).

**Repository:** `TongWu/javdb_autospider_proxycoordinator`, branch off `main` (af55faf). All paths below are relative to that repo.

## Global Constraints

- `LOGIN_PROXY_BLOCK_TTL_SEC`: new `[vars]` entry in `wrangler.toml` beside the P2-C tunables, string value, default `"86400"`.
- A snapshot written before this change reads as `last_success_proxy = proxy_name` and `login_blocked = {}`.
- `invalidate` must not clear `last_success_proxy` or `login_blocked`.
- `record_attempt` without `reason` behaves exactly as today. The free-text `detail` field is not touched.
- The lease clamp stays `[5_000, 300_000]` ms. The ADR's 300 s lease is a client-side `ttl_ms`; the Worker already allows it.
- New alert kind string: `login_all_blocked`.
- Deploy is manual (`wrangler deploy`) and done by the repo owner. Nothing in this plan deploys.

## Review Focus

- Old snapshot with neither new field: `GET /login_state` returns `last_success_proxy` equal to its `proxy_name` and `login_blocked` equal to `{}`; no throw.
- `reason` sent with `outcome: "success"`, or an unknown `reason` string: ignored, no block written.
- A block entry whose `blocked_until` has passed: absent from `GET /login_state` and not counted as blocked by `report_all_blocked`.
- `report_all_blocked` with an empty list, a non-array, or an empty proxy name: HTTP 400, no alert.
- `report_all_blocked` where one listed proxy is not blocked: `first: false`, no alert recorded.
- A proxy re-blocked inside the alerted window, or a second runner reporting a different list inside it: `first: false`.

---

### Task 1: Snapshot fields, `GET /login_state`, `publish`

**Files:**
- Modify: `src/types.ts` (`Env`, `LoginStateGetResponse`, new default constant near `DEFAULT_LOGIN_COOLDOWN_*`)
- Modify: `src/global_login_state.ts` (`GlobalLoginStateData`, `loadState`, `handleGet`, `handlePublish`)
- Modify: `wrangler.toml` (new var and comment)
- Test: `test/global_login_state.test.ts`

**Interfaces:**
- Produces:
  - `Env.LOGIN_PROXY_BLOCK_TTL_SEC?: string`
  - `export const DEFAULT_LOGIN_PROXY_BLOCK_TTL_SEC = 86_400` in `src/types.ts`
  - `LoginStateGetResponse.last_success_proxy: string | null` and `LoginStateGetResponse.login_blocked: Record<string, number>` (proxy name to `blocked_until` ms epoch)
  - In `src/global_login_state.ts`: `function loadBlockTtlMs(env: Env): number` and `function pruneLoginBlocked(blocked: Record<string, number>, now: number): Record<string, number>`; snapshot fields `last_success_proxy?: string | null` and `login_blocked?: Record<string, number>`.
- Consumes: nothing from earlier tasks.

- [ ] **Step 1: Write the failing tests** in `test/global_login_state.test.ts`, in the existing `get` and `publish` describes:
  - `get returns last_success_proxy and an empty login_blocked on a fresh DO`: assert `null` and `{}`.
  - `publish sets last_success_proxy`: after a lease and publish for `P1`, `getState().last_success_proxy === "P1"`.
  - `invalidate keeps last_success_proxy`: after the publish then `invalidate`, `proxy_name === null` and `last_success_proxy === "P1"`.
  - `old snapshot defaults`: use the file's existing seed helper pattern (`runInDurableObject` with `state.storage.put("state", ...)`) to store a snapshot with `proxy_name: "Pold"` and no new fields; `getState()` returns `last_success_proxy === "Pold"` and `login_blocked` equal to `{}`.
  - `publish clears the block entry of the publishing proxy`: seed `login_blocked: { P1: Date.now() + 60_000, P2: Date.now() + 60_000 }`, publish through `P1`, expect only `P2` left.
  - `get omits expired block entries`: seed `{ P1: Date.now() - 1, P2: Date.now() + 60_000 }`, expect only `P2`.
- [ ] **Step 2: Run to verify they fail:** `npx vitest run test/global_login_state.test.ts`. Expected: the new tests FAIL on missing fields.
- [ ] **Step 3: Implement** the types, constant and Env field; the two helpers; `loadState` defaulting (`last_success_proxy ?? proxy_name`, `login_blocked ?? {}`); `handleGet` returning both new fields with expired entries pruned in memory and no storage write; `handlePublish` setting `last_success_proxy = proxyName` and deleting `login_blocked[proxyName]` (prune expired entries in the same write). `loadBlockTtlMs` reads `env.LOGIN_PROXY_BLOCK_TTL_SEC`, falls back to the default for empty, non-numeric or non-positive values, and returns milliseconds. Add the `wrangler.toml` var with a comment in the style of the P2-C block.
- [ ] **Step 4: Run to verify they pass:** `npx vitest run test/global_login_state.test.ts && npm run typecheck`. Expected: all PASS, no type errors.
- [ ] **Step 5: Commit** `feat(login-state): remember last success proxy and expose login_blocked`.

### Task 2: `record_attempt` reason sets a block

**Files:**
- Modify: `src/global_login_state.ts` (`handleRecordAttempt`)
- Modify: `src/types.ts` (`RecordAttemptRequest`)
- Test: `test/global_login_state.test.ts`

**Interfaces:**
- Produces: `RecordAttemptRequest.reason?: "cf_challenge"`. A failure with `reason: "cf_challenge"` sets `login_blocked[proxy] = now + loadBlockTtlMs(env)`.
- Consumes: Task 1's `login_blocked` field and `loadBlockTtlMs`.

- [ ] **Step 1: Write the failing tests** in the `record_attempt` describe:
  - `cf_challenge failure blocks the proxy for the TTL`: post `{ holder_id, proxy_name: "P1", outcome: "failure", reason: "cf_challenge" }`; `getState().login_blocked.P1` is within a second of `server_time + 86_400_000`.
  - `reason with success is ignored`: post a success with the reason; `login_blocked` stays `{}`.
  - `unknown reason is ignored`: post a failure with `reason: "other"`; `login_blocked` stays `{}`, response still 200.
  - `no reason behaves as before`: a plain failure leaves `login_blocked` empty and increments `recent_failure_count`.
  - `detail is untouched`: the stored `login_event_log` row still carries the posted `detail` verbatim.
- [ ] **Step 2: Run to verify they fail.** Expected: the first test FAILs.
- [ ] **Step 3: Implement** the optional field in `handleRecordAttempt`: read `body.reason`, and only for `outcome === "failure" && reason === "cf_challenge"` write the block (pruned map, clipped proxy name) in the same `persistState` call that stores `recent_attempts`.
- [ ] **Step 4: Run to verify they pass:** `npx vitest run test/global_login_state.test.ts`.
- [ ] **Step 5: Commit** `feat(login-state): record_attempt reason cf_challenge blocks the proxy`.

### Task 3: `POST /login_state/report_all_blocked`

**Files:**
- Modify: `src/global_login_state.ts` (new `handleReportAllBlocked`, route case `/do/login_state/report_all_blocked`, snapshot field `last_all_blocked_alert_until?: number | null`)
- Modify: `src/index.ts` (route case `/login_state/report_all_blocked`, doc comment list)
- Modify: `src/types.ts` (`AlertKind`, request and response types)
- Modify: `src/alert_dispatcher.ts` (the kinds list near line 105), `src/dashboard_html.ts` (label near line 794)
- Test: `test/global_login_state.test.ts`

**Interfaces:**
- Produces:
  - Request `{ holder_id: string, proxies: string[] }`; response `{ all_blocked: boolean, first: boolean, blocked_until_ms: number, server_time: number }`. `blocked_until_ms` is the earliest listed `blocked_until`, or `0` when `all_blocked` is false.
  - `AlertKind` gains `"login_all_blocked"`.
- Consumes: Task 1's `login_blocked` and `pruneLoginBlocked`; the existing `recordAndDispatch(env, alert)`.

- [ ] **Step 1: Write the failing tests** in a new `describe("report_all_blocked")`:
  - `all listed proxies blocked: first is true once, then false`: seed two blocked proxies, call twice with the same list; first call returns `all_blocked: true, first: true`, second returns `first: false`.
  - `a new episode alerts again once the previous alert's blocks have expired`: after the first call, seed `last_all_blocked_alert_until` in the past with new `blocked_until` values and call again; `first` is `true`.
  - `a rolling re-block inside the alerted window does not alert again`: after the first call, change the earliest `blocked_until` (one proxy re-blocked) while the window is still open; `first` is `false`.
  - `different proxy lists inside the window do not flip-flop`: a second report with a subset or the same list returns `first: false`.
  - `inherited names are ordinary`: `constructor` and `toString` report `all_blocked: false` while unblocked and `true` once blocked; `__proto__` and names over 256 characters are rejected with 400 (record_attempt ignores them), so distinct names never collide.
  - `one proxy unblocked`: seed one of two; response `all_blocked: false, first: false, blocked_until_ms: 0`.
  - `expired entries do not count`: seed one expired and one live entry for a two-proxy list; `all_blocked: false`.
  - `400 on bad bodies`: `proxies: []`, `proxies: "P1"`, a list containing `""`, and a missing `holder_id` each return 400.
  - `route is authenticated`: no bearer token returns 401.
  - `alert id is deterministic`: the alert recorded for an episode has id `loginblk-<blocked_until_ms>` (read it back through the existing `/alerts` listing).
- [ ] **Step 2: Run to verify they fail.** Expected: 404 or missing-route failures.
- [ ] **Step 3: Implement** `handleReportAllBlocked(request: Request): Promise<Response>`: validate; prune; if every listed proxy has a live block, compute `earliest` and `latest`, build id `loginblk-${earliest}`; when `now >= (data.last_all_blocked_alert_until ?? 0)`, persist `last_all_blocked_alert_until = latest` first, then call `recordAndDispatch` with an `AlertEvent` of kind `login_all_blocked`, severity `warning`, a short summary and `details: { proxies, earliest_blocked_until_ms }`, and return `first: true`; otherwise `first: false`. Persisting before dispatching keeps the dedupe correct even when dispatch fails. Add the route in both files, the `AlertKind` member, the kinds-list entry and a dashboard label. Cap `proxies` at 64 entries. Names are used as is (never clipped): each must be 1 to 256 characters and not `__proto__`, otherwise 400; membership uses `Object.hasOwn`.
- [ ] **Step 4: Run the whole suite:** `npm test && npm run typecheck`. Expected: all PASS.
- [ ] **Step 5: Commit** `feat(login-state): report_all_blocked route with per-window dedupe`.

### Task 4: Docs and deploy checklist

**Files:**
- Modify: `README.md` (the `GET /login_state` row near line 244, a row for `report_all_blocked`, the `record_attempt` row's request shape, the test-count mention near line 110)
- Modify: `wrangler.toml` comment (if Task 1 left it short)

**Interfaces:** none.

- [ ] **Step 1: Update `README.md`** so the `GET /login_state` response lists `last_success_proxy` and `login_blocked`, `record_attempt` documents the optional `reason`, and the new route has its own row.
- [ ] **Step 2: Run** `npm test && npm run typecheck`. Expected: PASS.
- [ ] **Step 3: Commit** `docs: document login block state and report_all_blocked`, then open the PR against `main` and leave the merge to the owner.
- [ ] **Step 4 (owner, after merge): deploy and verify.** Run `wrangler deploy`. Then, with `PROXY_COORDINATOR_TOKEN` in the environment, run `curl -s -H "Authorization: Bearer $PROXY_COORDINATOR_TOKEN" "$PROXY_COORDINATOR_URL/login_state" | jq '{last_success_proxy, login_blocked}'` and confirm both keys are present. Never print the full response: it carries the decrypted `cookie`. Run `scripts/verify_proxy_coordinator_deploy.sh` from the main repo. Expected: both succeed. Only then start IMP-ADR063-02.
