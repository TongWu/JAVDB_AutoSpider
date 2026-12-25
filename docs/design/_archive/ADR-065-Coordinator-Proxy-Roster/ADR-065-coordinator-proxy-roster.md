# ADR-065: Coordinator-Owned Proxy Roster

**Status:** Completed
**Date:** 2026-12-24
**Author:** Ted
**Related Implementation Plans:** [IMP-ADR065-01](IMP-ADR065-01-worker-proxy-roster.md) (Phase 1, Worker), [IMP-ADR065-02](IMP-ADR065-02-cicd-pool-fetch.md) (Phase 2, CICD)
**D1 Write Class:** n/a <!-- the roster lives in a Durable Object; no D1 writes -->

## Context

Every GitHub Actions workflow that uses proxies receives the whole pool through
the `PROXY_POOL_JSON` secret. Adding a proxy means editing one long JSON secret
that GitHub never shows again, so the person editing it needs their own copy.

The Proxy Coordinator does not hold the pool:

- Proxies are passive. The coordinator never contacts them, and they never
  contact it. Runners send the traffic.
- What the coordinator knows as "seen" proxies (`proxies_seen`) is a list of
  names that runners upload from the secret when they register.
- [ADR-004](../ADR-004-Proxy-Discovery/ADR-004-proxy-discovery-via-runner-pool-upload.md)
  deliberately kept URLs and credentials out of the coordinator.

**Goal:** one place to add, change or remove a proxy, from the dashboard or from
the script that deploys a new proxy server. The next run picks it up.

## Decision

The coordinator stores the proxy roster and becomes the source of the pool for
GitHub Actions. The dashboard and scripts use the same HTTP API. Nothing is
installed on the proxy servers.

This supersedes the ADR-004 rule "never upload URLs or credentials". The rest of
ADR-004 (`proxies_seen` and runner uploads) stays.

### Approaches Considered

| Approach | Trade-off | Outcome |
|---|---|---|
| Roster API, used by the dashboard GUI and by deployment scripts | The coordinator now holds proxy credentials | **Chosen** by the owner; proxy IPs are fixed |
| An agent or cron job on each proxy that reports its address | Only useful when IPs change; one more thing to run on every server | Rejected |
| Keep the secret and script its update through the GitHub API | No Worker change, but secrets cannot be read back, so adding one entry still needs a full copy elsewhere | Rejected |

### Design Decisions

**Coordinator (Worker)**

D1. **Storage.** A `proxy_pool` table in the existing `RunnerRegistry` Durable
Object, next to `proxies_seen`. No new Durable Object class or Wrangler
migration. Columns: name (key), encrypted URLs, position, created and updated
time.

D2. **API.** One path, `/proxy_pool`:

| Call | Effect | Main token | Dashboard cookie | Registration token |
|---|---|---|---|---|
| `GET /proxy_pool` | List in pool order | Full URLs | Credentials and host masked | Refused |
| `POST /proxy_pool` | Add or change one proxy | Yes | Yes | Add only (D4) |
| `DELETE /proxy_pool?name=` | Remove one proxy | Yes | Yes | Refused |

`POST` body: `{ "name", "http", "https"?, "position"? }`.

- `https` is stored only when it differs from `http`; otherwise it is derived from
  `http` on read. Changing `http` alone therefore moves both. A new proxy goes to
  the end of the pool unless `position` is given.
- For an existing name, omitted fields keep their value, so the GUI can edit a
  proxy without ever showing its URL. An empty `https` returns to the default.
- `GET` returns `{name, http, https}` objects, the shape `PROXY_POOL` already
  uses. `position` is returned as well.

D3. **Validation.** The name is trimmed, 1 to 256 characters, without commas or
control characters (`proxy_ids` is comma-separated). URLs must parse, use
`http`, `https` or `socks5`, and have a host and a port. The roster holds at most
32 proxies, because `/recommend_proxy` ignores names after the 32nd. Errors never echo a URL.

D4. **Registration token.** A new optional Worker secret,
`PROXY_REGISTER_TOKEN`, for deployment scripts. It works only for
`POST /proxy_pool`:

- unknown name: added, `201`;
- same name with identical values: `200`, so a script can be run again safely;
- same name with different URLs: `409`. Changing a proxy needs the dashboard or
  the main token;
- `position` in the body: `403`. The first proxy gets special use (`single` mode,
  the login CLI default), so this token can only append.

A leaked registration token therefore cannot read credentials or redirect an
existing proxy. If the secret is unset, only this token path is disabled. The
main `PROXY_COORDINATOR_TOKEN` must not be placed on a proxy server.

D5. **Encryption.** URLs are stored with AES-GCM, using the same method as the
login cookie, under a separate secret `PROXY_POOL_ENCRYPTION_KEY`. Rotating
`PROXY_COORDINATOR_TOKEN` must not destroy the roster. If the key is missing, or
an entry cannot be decrypted, the main-token `GET` fails with `503`; it never
returns a partial pool or stores plain text. The dashboard still lists the
affected names so they can be entered again or deleted.

D6. **Dashboard GUI.** A "Proxy roster" panel lists name, masked address,
position and update time, with **Add**, **Edit** and **Delete**. Edit leaves the
URL fields blank and says that blank keeps the current value. Delete asks for
confirmation. Names go through the existing HTML escaping.

```
Proxy roster                                              [ + Add ]
#  Name            Address                 Updated
1  Tokyo-ARM1      http://***:***@***:7890  2026-12-24  [Edit] [Delete]
2  Milan-ARM1      http://***:***@***:7890  2026-12-24  [Edit] [Delete]
```

D7. **Health panel.** Adding a proxy also adds its name to `proxies_seen`, and
deleting removes it, so the existing panel follows the roster without waiting
for a run. A run that started before the deletion, or that uses its own pool, can
add the name back when it registers; the existing `DELETE /proxies_seen` removes it. Ban and throttle history is kept by name: deleting and re-adding the
same name keeps it, and a rename starts fresh.

**GitHub Actions (CICD)**

D8. **Fetch when `config.py` is generated**, not when the spider connects. Login,
probes and other steps read `PROXY_POOL` outside the spider. The pool is fixed
for the run; roster changes apply to the next run. The generator stays
standard-library only.

D9. **Precedence.** A non-empty `PROXY_POOL_JSON` wins. Otherwise the roster is
fetched. Deleting the secret is the switch, and restoring it is the rollback. An
explicit `[]` means "no proxies" and does not fetch. With no coordinator URL
configured there is no fetch either, and an empty pool behaves as it does today:
self-hosters without a coordinator see no change. The log states which source
was used and how many proxies it had.

D10. **Opt-in per workflow.** The generator fetches only when called with
`--proxy-pool required` or `--proxy-pool optional`:

| Mode | On failure or an empty roster | Workflows |
|---|---|---|
| `required` | Fail the job | DailyIngestion, AdHocIngestion, TestIngestion, SubscriptionMonitor, BackfillTorrentQuality, Migration, IndexProbe, SiteContractSentinel, CFBypassProbe, ProxyLoginProbe, ProxyUnban |
| `optional` | Warn and continue with an empty pool | QBFileFilter, RollbackD1, StaleSessionCleanup |

`required` prevents a run from silently contacting JavDB from the runner's own
IP. A rollback must not depend on the coordinator. Workflows that do not use the
pool, and the fallback notification config, do not pass the flag. The fetch is
tried 3 times with a short timeout, and only over HTTPS (or to localhost).

*Amended during review:* a run that does not need proxies is treated as
`optional`: every proxy switch off, `no_proxy` on, a schema-only Migration, or
`ProxyUnban` for named proxies. A
paused DailyIngestion or AdHocIngestion skips its config steps.

D11. **Missing variables.** IndexProbe, SiteContractSentinel, CFBypassProbe and
ProxyLoginProbe do not receive `PROXY_COORDINATOR_URL` and
`PROXY_COORDINATOR_TOKEN` today and must.

D12. **Log masking.** Each URL, host and password is registered with
`::add-mask::`. Masks last for one job, so this happens both when `config.py` is
generated and in the `restore-encrypted-config` action that later jobs use.

*Amended during review:* GitHub drops a job output that contains a masked value.
A password such as `true` or `2026` would drop the `paused` flag or the session
ID. Passwords, and host names without a dot, are therefore only masked as part
of a URL. A value that contains a line break is not masked, because GitHub masks
each of its lines separately.

## Registering from a deployment script

```bash
# Test the proxy first, then register it. Safe to run again.
curl -fsS --max-time 20 -x "$PROXY_URL" -o /dev/null https://www.cloudflare.com/cdn-cgi/trace
jq -n --arg name "$PROXY_NAME" --arg http "$PROXY_URL" '{name: $name, http: $http}' |
  curl -fsS -X POST "$PROXY_COORDINATOR_URL/proxy_pool" \
    -H "Authorization: Bearer $PROXY_REGISTER_TOKEN" \
    -H 'Content-Type: application/json' --data @-
```

This goes into the handbook. The CF bypass container is still deployed
separately, as today.

## Goals, Non-Goals, Anti-Goals

- **Non-goals:** health checks by the coordinator, roster changes during a run,
  a page in the Web frontend, per-proxy CF bypass ports, changes to local or
  Docker deployments that use a hand-written `config.py`.
- **Anti-goals:** a run that quietly goes direct because the pool was not
  loaded; full proxy URLs in the dashboard, logs or error messages.

## Consequences

### Positive

- Adding a proxy is one form or one script call, with no secret to rebuild.
- All workflows read the same pool, so they no longer drift from each other.
- Deployments that keep `PROXY_POOL_JSON` see no change.

### Negative

- Anyone holding `PROXY_COORDINATOR_TOKEN` can read every proxy credential. The
  same token can already read the JavDB login cookie.
- A leaked registration token can add an unwanted proxy, and a hostile proxy can
  see or alter unencrypted traffic, including CF bypass requests. The panel shows
  new entries; rotating the token stops further ones.
- Once the secret is deleted, `required` workflows cannot run while the
  coordinator is down.
- Losing `PROXY_POOL_ENCRYPTION_KEY` means entering the roster again.
- A deployment that uses the coordinator but has no proxies must set
  `PROXY_POOL_JSON` to `[]`, or `required` workflows fail with a message that
  says so.
- A roster edit between two run starts triggers the existing pool-drift warning.
  Its text must mention the roster.

## Rollout

1. Deploy the Worker with the two new secrets. Nothing reads the roster yet.
2. Import the current pool, from the owner's own copy of the JSON with a
   documented loop over the API, or through the GUI.
3. Merge the CICD change. The secret still wins, so nothing changes.
4. Compare names and order: the roster against the current pool.
5. Delete `PROXY_POOL_JSON`, run TestIngestion, and check the logged source and
   count. Restore the secret to roll back.

## Verification

- **Worker tests:** the D2 permission table; derived `https` after an `http` edit; `201` / `200` / `409`; validation;
  no plain text in storage; masked output for the cookie; missing or wrong key;
  main-token rotation; order.
- **CICD tests:** precedence, explicit `[]`, no flag means no request, both
  failure modes, retries, masks; and a check that every workflow passing
  `PROXY_POOL_JSON` also passes the coordinator variables and the right flag.

## Implementation Notes for the Builder

Left to the builder: where the shared encryption helper lives, exact panel
layout, timeouts, and error wording. Update the coordinator README, the handbook
in both languages, and `CONTEXT.md` (term: proxy roster), and add a
"partly superseded" note to ADR-004 in both languages.

## Implementation Roadmap

| Phase | Repository | Ships |
| --- | --- | --- |
| Phase 1 | Proxycoordinator | Roster storage, API, registration token, dashboard panel |
| Phase 2 | CICD | Fetch in the config generator, workflow wiring, masking, docs |
| Phase 3 | Operator | Import, compare, delete the secret |

## References

- [ADR-004](../ADR-004-Proxy-Discovery/ADR-004-proxy-discovery-via-runner-pool-upload.md): proxy discovery through runner uploads
- [ADR-063](../../ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.md): automatic login-proxy selection

## Status Log

- 2026-12-24: Proposed. A builder check settled derived `https`, the 32-proxy cap, append-only registration, and the no-coordinator case.
- 2026-12-24: Accepted by the owner; implementation plans added.
- 2026-12-24: Switched over. The `PROXY_POOL_JSON` secret is deleted; TestIngestion loaded 14 proxies from the roster.
- 2026-12-25: Completed. DailyIngestion succeeded with the 14 proxies from the roster.
