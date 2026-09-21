# BFR-040: preserve present deselected files during missing-files purge

**Status:** Fixed
**Date:** 2026-09-21
**Severity:** High (P1)
**Audit item:** B04
**Affected:** `javdb/integrations/qb/purge_missing_files.py`
**Tracking issue:** [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286)
**Translation:** [中文](BFR-040-purge-deselected-present-files.zh.md)

## Symptom

On audited baseline `2e4c96718017474d64c957466afec57fd716d32c`, a 7 GiB fully present `priority=0` file plus a 1 GiB absent file was assessed as 0 bytes present. After the normal stop and recheck, the purge could therefore call `delete_torrents(..., delete_files=True)` for an 8 GiB torrent. The reproduction used an isolated fake qB service; no live qB or real files were touched.

## Root Cause

`decide_delete_files()` skipped every file whose `(f.get("priority") or 0) == 0` before examining rechecked `progress`. Download selection is not physical-presence evidence: a file may be downloaded and later deselected, and a missing `priority` was also silently coerced to zero. The same `or 0` defaults for `size` and `progress` could turn incomplete or malformed evidence into an unsafe absence decision.

## Fix

The purge now derives presence only from each rechecked file's finite, non-negative `size` and finite `progress` in `[0, 1]`, irrespective of priority. It fails safe by keeping the torrent when the file list is empty, a row or required field is malformed, or total/threshold evidence is invalid; fully and partly present large deselected files thus block `delete_files=True`, while rechecked-absent deselected files retain the existing behavior. Focused pure-decision and fake-service regressions cover those cases, and the paired CLI references now state the contract.

## Side Effects

The age guard, stop → recheck flow, and dry-run semantics are unchanged: dry-run still stops and rechecks but never calls deletion. More uncertain qB API payloads are conservatively left stopped rather than deleting their files.

## Follow-Up

- [x] Implement and verify the scoped repair tracked in [#286](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/286).
- [x] **Fixing PR:** [#304](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/304).
