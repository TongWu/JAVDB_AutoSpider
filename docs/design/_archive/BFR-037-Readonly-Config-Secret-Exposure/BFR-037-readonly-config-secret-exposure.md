# BFR-037: redact all sensitive fields from readonly configuration responses

**Status:** Fixed
**Date:** 2026-09-21
**Severity:** High (P1)
**Audit item:** B01
**Affected:** `apps/api/services/context.py`, `apps/api/services/config_service.py`, `apps/api/infra/auth.py`
**Tracking issue:** [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283)
**Translation:** [中文](BFR-037-readonly-config-secret-exposure.zh.md)

## Symptom

The Python API's default `GET /api/config` response redacted only a small hand-maintained set of keys. It therefore returned configured values for `QB_PASSWORD_ADHOC`, `TELEGRAM_BOT_TOKEN`, `OPS_DIAGNOSIS_API_KEY`, `QUALITY_PROBE_QB_PASSWORD`, `CLOUDFLARE_API_TOKEN`, `PROXY_COORDINATOR_TOKEN`, `API_SECRET_KEY`, `ADMIN_PASSWORD`, `ADMIN_PASSWORD_HASH`, `READONLY_PASSWORD`, `READONLY_PASSWORD_HASH`, and `GH_ACTIONS_TOKEN` to a readonly caller. Where `API_SECRET_KEY` was configured, that response supplied material capable of signing an accepted admin JWT; this requires affected values to be present in `config.py` or the override store, and no real secrets were read during verification.

## Root Cause

`SENSITIVE_KEYS` was an incomplete, manually maintained set. `CONFIG_META_FIELDS` independently derived its `sensitive` flag from that set, while `mask_config()`, encrypted store writes, and masked-placeholder update handling also consulted it directly. The route only guards `include_secrets=true`, so the default and explicit-false paths delegated to `mask_config()` and exposed every omitted field.

## Fix

Introduced `SENSITIVE_CONFIG_KEYS` as the API configuration metadata source of truth and recorded the derived `sensitive` flag in `CONFIG_SCHEMA`. `CONFIG_META_FIELDS`, masking, encrypted store persistence, and `********` placeholder preservation now resolve sensitivity from that same schema metadata. The source includes all current configured credentials, tokens, password hashes, signing keys, and structured credential-bearing values (`PROXY_POOL`, `MEDIA_SERVERS`, and `RCLONE_CONFIG_BASE64`); proxy URLs retain their existing structured masking.

HTTP regression coverage injects synthetic values for every Issue #283 field and proves both default and `include_secrets=false` readonly responses redact them, do not disclose a usable signing key, preserve non-sensitive values and structured proxy masking, and leave the explicit admin `include_secrets=true` path unmasked. A focused store-write regression also proves a masked `API_SECRET_KEY` placeholder cannot overwrite the stored signing key.

**Fix Round 1:** authentication now delegates override-store reads to the same decrypting config-store reader, with an explicit store-path seam for isolated tests. A production-mode fresh-bootstrap regression verifies that encrypted `API_SECRET_KEY`, admin, and readonly password/hash overrides remain available after restart; this preserves encrypted at-rest storage without breaking authentication fallback.

**Fix Round 2:** classifying `API_SECRET_KEY` and the admin/readonly password hashes as sensitive meant a malformed `SECRETS_ENCRYPTION_KEY` could encrypt them with a per-process key that no restart can read (PR #306 review `discussion_r4064078658`). The merged [PR #314](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/314) key handling fails closed instead: a malformed key disables encryption, and any save that changes a sensitive field returns HTTP 500 before the store is touched. Both `PUT /api/config` and the change-password endpoint persist through that path, and a regression proves each auth field is refused under a malformed key.

**Fix Round 3:** review of the merged head found two remaining gaps (PR #306 review `discussion_r4109832539`, `discussion_r4109832544`). Single-proxy mode stores credentials in `PROXY_HTTP`/`PROXY_HTTPS` userinfo, so both fields are now sensitive and read `********`. Classifying `MEDIA_SERVERS` as sensitive had also turned its JSON list into the scalar placeholder (an empty list became `""`); it now stays a list whose `token` values read `********`, and a saved-back list restores each masked token from the saved server with the same `instance`, or fails with `422` when none exists.

**Fix Round 4:** review of that change found three more gaps in the `MEDIA_SERVERS` round trip (PR #306 review `discussion_r4109904309`, `discussion_r4109909530`, `discussion_r4109909527`, `discussion_r4109909525`). The masked token was restored from a read taken before the store lock, so a token rotated by a concurrent save could be written back to its old value; the restore now reads the saved list inside the same locked read-modify-write. Tokens were keyed by `instance` without checking uniqueness, so a duplicate could receive another server's token; a duplicate submitted `instance` now fails with `422`, and so does a masked value whose saved `instance` is not unique. A `base_url` could still carry userinfo credentials to readonly callers; its userinfo now reads `********@`, and a saved-back URL regains its credentials only if the rest of it is unchanged.

## Side Effects

The default configuration response's shape is unchanged, but newly classified sensitive fields now return `********` when non-empty. With `SECRETS_ENCRYPTION_KEY` configured, the same additional fields are encrypted when written to the override store and are decrypted consistently by both configuration and authentication readers; admins retain the explicit unmasked read path.

## Follow-Up

- [x] **Post-PR follow-up:** [PR #306](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/306)
- [x] Refuse to persist auth material under a malformed `SECRETS_ENCRYPTION_KEY` (PR #306 review `discussion_r4064078658`).
- [x] Redact single-proxy credentials and keep `MEDIA_SERVERS` a round-trippable list (PR #306 review `discussion_r4109832539`, `discussion_r4109832544`).
- [x] Restore masked `MEDIA_SERVERS` credentials under the store lock, reject ambiguous instances, and mask `base_url` userinfo (PR #306 review `discussion_r4109904309`, `discussion_r4109909530`, `discussion_r4109909527`, `discussion_r4109909525`).
- [ ] **Cross-repository follow-up:** under [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283), inspect and, if applicable, align the overlapping auth/config response contract in [`javdb-autospider-web`](https://github.com/tedwu/javdb-autospider-web). That repository is outside this checkout and no change to it is claimed by this BFR.
