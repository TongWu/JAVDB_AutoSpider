# BFR-044: propagate saved configuration overrides to launched CLI jobs

**Status:** Fixed — the [PR #314](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/314) candidate is locally verified; awaiting review and merge
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B08
**Affected:** `apps/api/services/config_service.py`, `apps/api/services/task_service.py`, `apps/api/services/system_service.py`, `javdb/infra/api_config_store.py`, `javdb/infra/config.py`, `javdb/spider/fetch/session.py`
**Tracking issue:** [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290)
**Translation:** [中文](BFR-044-api-override-cli-propagation.zh.md)

## Symptom

PUT-equivalent update returned ok and the API config read a synthetic new
`QB_URL`. The central accessor and an isolated Python child still read the old
`config.py` value; `_spawn_job` also supplied no configuration-source contract.
The finding concerned Python local execution, not the separate Worker backend.

## Root Cause

`update_config_payload()` intentionally performed a sparse store write so it
would not regenerate `config.py` and erase fields outside `CONFIG_MAP`. Its API
reader merged that store, but `javdb.infra.config.cfg()` only consulted the
imported `config.py` module. Every spawned CLI is a fresh interpreter, so it
could not inherit the API process's registered provider or its merged result.

## Fix

- The store now has a versioned explicit-override envelope
  (`version`, `overrides`, optional `legacy`). `cfg()` resolves only
  `overrides`, and only when the process explicitly supplies
  `JAVDB_API_CONFIG_STORE_PATH`. This confines store-first precedence to
  API-spawned Python jobs; API authentication and manually launched CLIs retain
  their documented source order. On the next sparse write, an unversioned
  dense legacy file is deterministically quarantined under `legacy`; only the
  fields explicitly changed by that request become active overrides. This is a
  conservative loss of ambiguous legacy override *effect*, not of its stored
  values: the old entries are retained but no longer silently mask `config.py`
  in a child process. A present unsupported `version` is neither interpreted
  as legacy nor rewritten: `build_api_child_env()` raises a sanitized
  `UnsupportedStoreVersionError` before `Popen`, and an opted-in child raises
  the same error instead of falling back to `config.py` or defaults. Writers
  also reject it while preserving its bytes. API bootstrap keeps a read-only fallback only for its
  declared authentication keys (`API_SECRET_KEY`, administrator/read-only
  names, passwords, and password hashes) held in `legacy`; it does not promote
  them or unrelated dense values into child overrides. Encrypted values for
  those supported authentication keys decrypt with the same Fernet key as
  child configuration; invalid key material or ciphertext fails closed. A
  genuinely absent explicit store retains the documented sparse-store
  fallback. Once the selected path exists, however, an OS read failure,
  invalid JSON, a non-mapping top-level value, or a version-1 `overrides` or
  `legacy` member that is present but not a mapping is a corrupt store: the
  parent and opted-in child raise one
  sanitized stable error before consuming `config.py` or defaults, and neither
  reader changes its bytes.
- `_spawn_job()`, the public `POST /api/jobs/spider` launcher, and the
  health-check/login CLI launchers pass only
  `JAVDB_API_CONFIG_STORE_PATH`, never a merged configuration or a secret
  value. `save_store()` writes the source atomically
  with owner-only (`0600`) permissions. One owner-only cross-process lock
  covers the entire read-modify-write transaction for configuration updates,
  direct cookie saves, and child refreshes, preventing lost sparse updates.
  POSIX uses `flock` and Windows uses `msvcrt` byte-range locking; a host with
  neither primitive fails writes closed rather than risking a lost update.
  The cross-process regression confirms the second writer attempts the lock
  while the first holds it, and loses an update under a lock-removal ablation.
  A non-empty invalid `SECRETS_ENCRYPTION_KEY` rejects only sensitive keys
  newly added or replaced by that request. During an unrelated sparse write,
  existing plaintext, legacy, and encrypted values that cannot be decrypted
  are retained; opaque ciphertext is not discarded or re-encrypted. Encryption
  classification depends on the presence of the `enc` key, not its truthiness,
  so malformed falsy payloads remain opaque and byte-exact through an
  unrelated sparse write rather than being laundered into readable values.
- When an API-spawned parallel child refreshes its JavDB session, the
  coordinator persists an accepted cookie through two writers:
  `persist_refreshed_cookie_to_config_file()` atomically updates `config.py`
  via `update_config_file()`, then `synchronize_explicit_session_cookie()`
  updates the explicit store when its path is set. With
  `LOGIN_VERIFICATION_URLS` configured, a cookie is accepted only after
  fixed-page verification succeeds; a verification failure clears the
  current-run handlers and never persists the rejected cookie, so a later child
  cannot reload it before a repaired `config.py`. Without verification URLs the
  coordinator keeps the compatible behavior of trusting the login response.
  `apps.cli.login` is not coordinator-managed: even when launched with the
  explicit store path, it updates only `config.py` and best-effort publishes
  login state, so it leaves a store-held cookie unchanged. The routed
  `POST /api/login/refresh` writes the store itself through
  `update_config_payload()`.
  If a permitted override persistence attempt fails, the successful login emits
  a sanitized diagnostic and still installs and returns the fresh cookie for
  the current run, retaining the existing `config.py` update/direct-cookie
  fallback.
- A child caches the first successfully resolved override snapshot for its
  process lifetime. Its core runtime-config accessor uses that same snapshot
  when no application provider exists, so a lazy cookie synchronization cannot
  install a live provider or mix network settings from a later store
  generation; a subsequent job starts a new process and reads the later one.
- The regression saves a synthetic override through the real API service and
  starts a fresh Python child that uses `cfg()`. It proves a future-version
  store blocks both parent launch and real child consumption without exposing
  stored values or changing source bytes; a genuinely unversioned dense store
  still quarantines safely and falls back to `config.py`. It also proves
  unchanged masked secrets are not persisted, untouched and custom `config.py`
  fields remain readable, valid encrypted secrets survive a fresh child read,
  a missing store still permits fallback, and a present truncated, unreadable,
  or structurally invalid store blocks both parent launch and real-child consumption without
  source-byte mutation or stored-value disclosure. It also covers every falsy
  malformed encrypted payload with a valid Fernet key, proving an unrelated
  sparse save preserves it opaquely and the next real child remains
  fail-closed; invalid keys fail before acknowledgement, and job
  command/environment metadata contains no saved secret.

## Side Effects

Only explicitly opted-in child processes see API-managed values before their
corresponding `config.py` values. This preserves API authentication's
`env > config.py > override store > default` order and does not modify
D1/SQLite routing, regenerate `config.py`, change the Worker backend, or
alter API response redaction. A non-empty invalid encryption key now blocks a
sensitive save rather than acknowledging a value the child cannot decrypt;
it does not cause unrelated saves to erase existing opaque ciphertext. The
absence exception is deliberately narrow: it applies only when the selected
store does not exist. A present unreadable, invalid-JSON, non-mapping, or
structurally invalid version-1 store never falls through to `config.py` or
defaults, while a present `enc` key is never treated
as plaintext merely because its payload is falsy.
A coordinator-managed login in an API-spawned child no longer leaves a stale
cookie in the store to mask its refreshed `config.py` value on the next child,
provided the store write succeeds. A failed store write is logged and the
current run continues with the refreshed cookie, so a later child may still
read the stale store cookie ahead of the refreshed `config.py` value.

## Follow-Up

- [x] Verify the corrupt/unreadable-store and falsy-`enc` corrections in the scoped Python repair tracked in [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290).
- [x] Publish the repair in [PR #314](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/314); it remains awaiting review and merge.
- [ ] Coordinate the separate Worker configuration model if its dispatch path
  is brought into scope.

## Related Work

[#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283) / BFR-037
owns readonly configuration-response redaction. This repair deliberately does
not expand `SENSITIVE_KEYS`, alter `mask_config()`, or change router
authorization; integrate any future #283 patch by reviewing the shared
`config_service.py` context rather than cherry-picking it blindly.
