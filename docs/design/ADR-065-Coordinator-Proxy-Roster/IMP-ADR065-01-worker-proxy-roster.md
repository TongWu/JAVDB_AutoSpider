# Worker Proxy Roster Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Status:** Implemented; not deployed

**Goal:** Store the proxy pool in the coordinator, with one HTTP API used by deployment scripts, runners and the dashboard.

**Architecture:** A new `proxy_pool` SQL table in the `RunnerRegistry` Durable Object. Parsing, masking and table logic live in a new `src/proxy_roster.ts`; `RunnerRegistry` only routes to it. `src/index.ts` decides the caller's access level (`full`, `masked`, `register`) and passes it to the Durable Object, which applies it.

**Tech Stack:** TypeScript, Cloudflare Workers Durable Objects, vitest-pool-workers.

**Spec:** [ADR-065](ADR-065-coordinator-proxy-roster.md) D1 to D7. Phase 2 is [IMP-ADR065-02](IMP-ADR065-02-cicd-pool-fetch.md).

**Repository:** `TongWu/javdb_autospider_proxycoordinator`, branched from `main` (`e273c6d`). Paths are relative to that repo. Baseline: 482 tests pass.

## Global Constraints

- New secrets: `PROXY_POOL_ENCRYPTION_KEY` and the optional `PROXY_REGISTER_TOKEN`. No new Durable Object class, binding, migration tag or dependency.
- Name: trimmed, 1 to 256 characters, no commas or control characters. URL: scheme `http`, `https` or `socks5`, with a host and a port. At most 32 proxies.
- No response, error or log line outside a main-token `GET` contains a proxy URL, host, username or password.
- `https` is stored only when it differs from `http`.
- `src/dashboard_html.ts` is one template literal: backslashes in the inline script must be doubled, as in the existing `esc`.
- Deployment (`wrangler deploy`, `wrangler secret put`) is done by the owner. Nothing in this plan deploys.

## Review Focus

- `http://user:pass@host:80`: accepted. `new URL()` drops a default port, so the port check must read the raw string. (Task 2)
- Malformed JSON in `POST /proxy_pool`: `400`, and nothing from the body reaches the logs. The generic handler logs the parser's message, which quotes the input. (Task 3)
- Two scripts registering at the same moment: both proxies are stored with distinct positions; the same new name gives one `201` and one `200`. (Task 2)
- The dashboard polls every 5 s while someone is typing a URL: the form keeps its text. (Task 4)
- The encryption key was replaced: names stay listed, and posting a new `http` for a name repairs that entry. (Task 2)

---

### Task 1: Shared encryption helper

**Files:**
- Create: `src/secret_box.ts`
- Modify: `src/global_login_state.ts` (`getKey`, `encrypt`, `decrypt`, and the module-private `base64UrlEncode` / `base64UrlDecode`, which move)
- Test: `test/secret_box.test.ts`

**Interfaces:**
- Produces, in `src/secret_box.ts`:
  - `deriveAesKey(secret: string, salt: string, info: string): Promise<CryptoKey>`
  - `encryptString(key: CryptoKey, plaintext: string): Promise<string>`
  - `decryptString(key: CryptoKey, ciphertext: string): Promise<string>` (throws on any failure)

- [x] **Step 1: Write the failing tests.** The first one pins the stored-cookie format, so the live login cookie survives the deploy:

```ts
it("decrypts a cookie written before the refactor", async () => {
  const key = await deriveAesKey("test-token", "global-login-state-v1", "aes-gcm-key");
  expect(
    await decryptString(key, "AAECAwQFBgcICQoLHR3EwJGDRT5WL6igToxYM9rJxLR41lpl8eCAorY"),
  ).toBe("cookie-vector");
});
it("round-trips and uses a fresh IV", async () => {
  const key = await deriveAesKey("k", "s", "i");
  const a = await encryptString(key, "x");
  expect(await encryptString(key, "x")).not.toBe(a);
  expect(await decryptString(key, a)).toBe("x");
});
it("rejects the wrong key", async () => {
  const ct = await encryptString(await deriveAesKey("k1", "s", "i"), "x");
  await expect(decryptString(await deriveAesKey("k2", "s", "i"), ct)).rejects.toThrow();
});
```

- [x] **Step 2: Run to verify they fail:** `npx vitest run test/secret_box.test.ts`. Expected: FAIL, module not found.
- [x] **Step 3: Move the existing code** into `src/secret_box.ts` unchanged (HKDF-SHA256, AES-GCM 256, 12-byte IV, `base64url(iv ‖ ct)`), and make `GlobalLoginState` call it. Keep its cached key, its `PROXY_COORDINATOR_TOKEN unset` error, and its salt and info values.
- [x] **Step 4: Verify:** `npx vitest run test/secret_box.test.ts test/global_login_state.test.ts && npm run typecheck`. Expected: PASS.
- [x] **Step 5: Commit** `refactor(login-state): extract the AES-GCM helper`.

### Task 2: Roster storage in RunnerRegistry

**Files:**
- Create: `src/proxy_roster.ts`
- Modify: `src/runner_registry.ts` (table in the constructor, route `/do/proxy_pool`, handler)
- Modify: `src/types.ts` (`Env.PROXY_POOL_ENCRYPTION_KEY?: string`, `Env.PROXY_REGISTER_TOKEN?: string`)
- Modify: `vitest.config.ts` (bindings `PROXY_POOL_ENCRYPTION_KEY: "test-roster-key"`, `PROXY_REGISTER_TOKEN: "test-register-token"`)
- Test: `test/proxy_roster.test.ts`

**Interfaces:**
- Consumes: Task 1's three functions. Salt `proxy-roster-v1`, info `aes-gcm-key`.
- Produces, in `src/proxy_roster.ts`:
  - `type RosterAccess = "full" | "masked" | "register"`
  - `const MAX_ROSTER_SIZE = 32`
  - `isValidProxyUrl(raw: string): boolean`
  - `maskProxyUrl(raw: string): string`: `http://u:p@1.2.3.4:7890` becomes `http://***:***@***:7890`; without credentials, `http://***:7890`
- Produces, on the Durable Object: `GET` / `POST` / `DELETE` `/do/proxy_pool?access=<RosterAccess>`, with `&name=` for `DELETE`.

Table: `proxy_pool(name TEXT PRIMARY KEY, http_enc TEXT NOT NULL, https_enc TEXT, position INTEGER NOT NULL, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL)`.

Responses (all with `cache-control: no-store`):

| Request | Status and body |
|---|---|
| `GET`, `full` | `200 {proxies: [{name, http, https, position}], server_time}` in position order |
| `GET`, `masked` | `200 {proxies: [{name, http, https, position, created_ms, updated_ms, error?}], server_time}`; an unreadable entry has `http: null, https: null, error: "undecryptable"` |
| `POST` | `201 {status: "created", name, position}`, or `200` with `status` `"updated"` or `"unchanged"` |
| `DELETE` | `200 {deleted: boolean, server_time}`; works without the key |
| Invalid field | `400 {error}` with `invalid_name`, `invalid_http`, `invalid_https` or `invalid_position` |
| Missing `http` for a new or unreadable entry | `400 {error: "http_required"}` |
| `register` with `position` | `403 {error: "position_not_allowed"}` |
| `register`, existing name, other URLs or unreadable entry | `409 {error: "exists_with_different_urls"}` |
| 33rd proxy | `409 {error: "roster_full"}` |
| Key unset on `POST` or full `GET` | `503 {error: "roster_key_missing"}` |
| Any unreadable entry on full `GET` | `503 {error: "roster_undecryptable"}` |

- [x] **Step 1: Write the failing unit tests** for the pure functions:

```ts
it.each([
  "http://1.2.3.4:7890", "https://h.example:443", "http://u:p%40ss@h:80",
  "socks5://u:p@h:1080", "http://[2001:db8::1]:8080",
])("accepts %s", (u) => expect(isValidProxyUrl(u)).toBe(true));
it.each([
  "", "1.2.3.4:7890", "ftp://h:21", "http://h", "http://h:0", "http://h:65536",
  "http://u:p@ss@h:80", "http://h:80/path", "http://h :80", "http://h:80\n",
])("rejects %j", (u) => expect(isValidProxyUrl(u)).toBe(false));
```

- [x] **Step 2: Write the failing Durable Object tests.** Call the stub directly (`env.RUNNER_REGISTRY_DO.get(idFromName("runners"))`), so routes and auth stay in Task 3:
  - `creates in order`: `A`, `B`, then `C` with `position: 1` gives `C, A, B` with positions `1, 2, 3`.
  - `moves an existing proxy`: with `A, B, C`, `{name: "C", position: 2}` gives `A, C, B`, URLs unchanged. A position past the end is clamped; `0`, `1.5` and `"1"` give `400`.
  - `https follows http`: post `A` with `https` equal to `http`, then only a new `http`; a full `GET` returns the new URL for both.
  - `custom https is kept, and an empty https resets it`.
  - `omitted http keeps the URL` for an existing name; for a new name it is `400 http_required`.
  - `register access`: create is `201`; an identical repeat is `200 unchanged`; another URL is `409` and the stored URL is unchanged; `position` is `403`.
  - `limit`: the 33rd new name is `409 roster_full`; updating an existing one still works.
  - `no plain text at rest`: read the row with `runInDurableObject`; neither `http_enc` nor `https_enc` contains the host or password.
  - `wrong key`: overwrite `http_enc` with `"AAAA"`. Full `GET` is `503`; masked `GET` lists the name with `error`; `{name, http}` with full access repairs it.
  - `concurrent posts`: `Promise.all` of two different new names gives two rows with positions `1, 2`; of the same new body, statuses `200` and `201`.
  - `proxies_seen follows the roster`: create adds the name, `DELETE` removes it.
- [x] **Step 3: Run to verify they fail:** `npx vitest run test/proxy_roster.test.ts`.
- [x] **Step 4: Implement.**
  - `isValidProxyUrl` uses one anchored regular expression on the raw string plus a port range check, and a 2048-character limit. Do not use `new URL()`. URLs are stored exactly as sent.
  - Run every `POST` and `DELETE` inside `this.state.blockConcurrencyWhile`, because `crypto.subtle` awaits otherwise let two writes interleave. Catch errors inside the callback: one that escapes resets the Durable Object.
  - After each write, renumber positions to `1..n`.
  - Derive the key on first use and cache it. A missing key is an ordinary `503`, not an exception.
- [x] **Step 5: Verify:** `npx vitest run test/proxy_roster.test.ts test/proxies_seen.test.ts test/runner_registry.test.ts && npm run typecheck`. Expected: PASS.
- [x] **Step 6: Commit** `feat(roster): store the encrypted proxy pool in RunnerRegistry`.

### Task 3: Public route and access levels

**Files:**
- Modify: `src/index.ts` (auth gate, `COOKIE_AUTH_PATHS`, `GET_ALLOWED_PATHS`, `DELETE_ALLOWED_PATHS`, route case, header comment)
- Test: `test/proxy_roster_routes.test.ts`

**Interfaces:**
- Consumes: Task 2's Durable Object route and `RosterAccess`.
- Produces: `GET` / `POST` / `DELETE /proxy_pool` as in ADR-065 D2.

- [x] **Step 1: Write the failing tests:**
  - The permission table. Main token: `GET` full, `POST`, `DELETE`. Cookie: `GET` masked, `POST`, `DELETE`. Registration token: `POST` only, `401` for `GET` and `DELETE`, and `401` for `POST /lease` and `POST /proxies/ban`. No credentials: `401`.
  - `a request with both the main token and a cookie gets full access`.
  - `?access=full from a cookie or registration-token client is ignored`.
  - `registration disabled`: with `PROXY_REGISTER_TOKEN` unset, a request with an empty or any other bearer token is `401`.
  - `malformed JSON`: body `{"http":"http://u:hunter2@h:1"` gives `400 {error: "invalid_json"}`; a spy on `console.error` never sees `hunter2`. A JSON `null` or array body is also `400`.
  - `a name with spaces and "&" can be deleted`.
- [x] **Step 2: Run to verify they fail:** `npx vitest run test/proxy_roster_routes.test.ts`.
- [x] **Step 3: Implement.** Accept the registration token only when the path is `/proxy_pool` and the method is `POST`, compared with `constantTimeEqual`, after `checkAuth` and the cookie. Access is `full` for the main token, else `masked` for the cookie, else `register`. Build the Durable Object query from that value and `name` only; never forward client query parameters. Parse the body in the route with its own `try`.
- [x] **Step 4: Verify:** `npm test && npm run typecheck`. Expected: all PASS.
- [x] **Step 5: Commit** `feat(roster): add the /proxy_pool API and registration token`.

### Task 4: Dashboard panel

**Files:**
- Modify: `src/dashboard_html.ts` (panel above "Per-proxy state", `zh` strings, render and click handling)
- Test: `test/dashboard_html.test.ts`

**Interfaces:**
- Consumes: Task 3's API with the dashboard cookie.
- Produces: `#proxy-roster` (table body, re-rendered), `#proxy-roster-count`, `#proxy-roster-form` (static form, never re-rendered); buttons `data-roster-add`, `data-roster-edit="<name>"`, `data-roster-delete="<name>"`; functions `loadProxyRoster()` and `renderProxyRoster(proxies)`.

- [x] **Step 1: Write the failing tests** in the file's existing string-assertion style: the panel and form ids exist; the form is outside `#proxy-roster`; names and addresses go through `esc(`; delete calls `confirm(`; every new `data-i18n` key has a `zh` entry; the URL inputs have `autocomplete="off"`.
- [x] **Step 2: Run to verify they fail:** `npx vitest run test/dashboard_html.test.ts`.
- [x] **Step 3: Implement.**
  - Columns: position, name, address (show `https` too when it differs), updated, buttons. An unreadable entry shows "cannot be decrypted, enter the URL again".
  - The form has name, HTTP URL, HTTPS URL (optional), position (optional), Save, Cancel and an inline message area. It is hidden until **Add** or **Edit**. On edit the name is read-only and the URL fields are empty, with the hint "Leave blank to keep the current value".
  - An **Edit** form also has a "Use the HTTP URL for HTTPS" checkbox, which sends `https: ""`. Blank fields are otherwise left out of the request.
  - Show the API's `error` value on failure and keep the form open. After success, hide the form and reload the list.
  - `refresh()` also calls `loadProxyRoster()`; a roster failure must not stop the rest of the dashboard from rendering.
- [x] **Step 4: Verify:** `npm test && npm run typecheck`. Expected: all PASS.
- [x] **Step 5: Check in a browser** with `npx wrangler dev --local`, test values in an untracked `.dev.vars`, and the pre-installed Playwright: sign in, add two proxies, wait 12 seconds with half-typed text in the form, edit, reorder, delete, switch to Chinese. Expected: the text survives polling, no console errors, and no URL, host or password in the page or in the cookie `GET` response. Take one screenshot. Remove `.dev.vars` afterwards.
- [x] **Step 6: Commit** `feat(dashboard): add the proxy roster panel`.

### Task 5: Docs and deployment checklist

**Files:**
- Modify: `README.md` (auth section, API table, secrets, a "Proxy roster" section, test count), `wrangler.toml` (the "Secrets" comment only)

- [x] **Step 1: Document** the permission table, the registration script from ADR-065, the response codes above, and the import loop:

```bash
jq -c '.[]' proxy_pool.json | while read -r entry; do
  curl -fsS -X POST "$PROXY_COORDINATOR_URL/proxy_pool" \
    -H "Authorization: Bearer $PROXY_COORDINATOR_TOKEN" \
    -H 'Content-Type: application/json' --data "$entry"
done
```

  And the owner's deployment steps: `openssl rand -hex 32 | wrangler secret put PROXY_POOL_ENCRYPTION_KEY`, the same for `PROXY_REGISTER_TOKEN`, then `wrangler deploy`. Say that the encryption key must be kept in a password manager.
- [x] **Step 2: Verify** that the import loop preserves order and skips nothing, against `wrangler dev --local` with a three-entry file.
- [x] **Step 3: Commit** `docs: describe the proxy roster`.
