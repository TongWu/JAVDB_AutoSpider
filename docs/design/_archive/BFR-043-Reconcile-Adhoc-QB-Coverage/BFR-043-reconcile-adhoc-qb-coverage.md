# BFR-043: include ad hoc qB before inferring absent downloads

**Status:** Fixed — archived in `docs/design/_archive/BFR-043-Reconcile-Adhoc-QB-Coverage/`; published in open PR [#311](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/311), awaiting review and merge
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B07
**Affected:** `javdb/ops/reconcile/service.py`, `javdb/infra/config_generator.py`, and `.github/workflows/ReconcileLibrary.yml`
**Tracking issue:** [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289)
**Fix PR:** [#311](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/311)
**Translation:** [中文](BFR-043-reconcile-adhoc-qb-coverage.zh.md)

## Symptom

All active outcomes were compared with only the primary qB snapshot. A synthetic active ad hoc outcome became `failed` with `errors=[]` after the missing threshold. The old endpoint construction ignored ad hoc settings; no live qB was queried during reproduction or verification.

## Root Cause

`AcquisitionOutcome` stores a qB hash but no qB-instance discriminator. The reconciliation service loaded all active records, then constructed only one primary client and treated that single snapshot as globally complete. Scanning two category names on the primary client did not cover a separate `QB_URL_ADHOC` endpoint, so an old but healthy ad hoc torrent could enter the absent-state branch and become `stalled` or `failed`.

The remediation initially wired the optional adhoc endpoint into the workflow, but config generation inferred `QB_ALLOW_INSECURE_HTTP` from only `QB_URL`. A valid HTTPS primary plus HTTP adhoc deployment therefore generated a secure-only flag and rejected the adhoc factory before collection. A later exact-head review found three remaining boundary omissions: `ReconcileLibrary.yml` did not expose explicit repository `QB_ALLOW_INSECURE_HTTP` or `REQUEST_TIMEOUT` values to the generator, and neither primary nor adhoc factory passed generated `REQUEST_TIMEOUT` to `QBittorrentClient`. The policy omission could silently override an operator's secure-only choice; the timeout omissions left a reachable qB request unbounded or silently replaced a configured bound with the default.

## Fix

The service now returns labelled primary and optional ad hoc client factories from `QB_URL_ADHOC`, falling back to primary credentials when the optional ad hoc credentials are empty. Each factory construction/login and each subsequent qB read is isolated by instance, so one failure is returned as an instance-labelled error without preventing successful instances from advancing records. Observations are merged incrementally by category and item, prefer `completed` over `downloading` for a shared hash, and permit absence inference only when every applicable configured instance/category/item read succeeds; no unseen record can be marked `stalled` or `failed` after any incomplete read.

The reconcile workflow now supplies the optional ad hoc inputs plus repository Variables `QB_VERIFY_TLS`, `QB_ALLOW_INSECURE_HTTP`, and `REQUEST_TIMEOUT` to config generation. Generated configuration permits plain HTTP only when either configured qB URL explicitly uses it, while an explicit `QB_ALLOW_INSECURE_HTTP=False` remains authoritative; it also preserves TLS verification by default and passes an explicit `QB_VERIFY_TLS=False` to both qB clients for self-signed HTTPS endpoints. Both labelled qB client factories now propagate `REQUEST_TIMEOUT`, so login and torrent-list requests receive the operator-configured bound (or the 30-second workflow default). This supports an HTTPS primary plus HTTP adhoc instance without weakening HTTPS-only deployments or leaving either reconcile client unbounded. The CLI already routes its default categories through `ReconcileOptions`; its operator documentation now specifies multi-instance coverage, partial-read handling, and the resulting exit code. No D1 schema or ownership-contract change was required: `AcquisitionOutcome` remains D1-canonical and the ownership pass continues to consume only reconciled outcome states.

## Side Effects

An unavailable optional ad hoc endpoint now delays absence classification rather than risking a false terminal `failed` state. This is intentionally conservative: the CLI exits `2` with the recorded read error, allowing operators to restore coverage and retry. Hashes shared by both instances are counted once; `completed` wins so a duplicate, older downloading observation cannot regress an outcome.

## Follow-Up

- [x] Implement and verify the scoped repair tracked in [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289).
- [x] Replace the reservation with the completed bilingual root-cause and fix record.
- [x] Push the fix and link open PR [#311](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/311).
- [ ] Merge PR [#311](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/311) after review approval.
