# BFR-039: prevent recovery compaction from losing concurrent appends

**Status:** Fixed
**Date:** 2026-09-21
**Severity:** High (P1)
**Audit item:** B03
**Affected:** [javdb/storage/d1_recovery.py:546](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/storage/d1_recovery.py#L546)
**Tracking issue:** [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285)
**Translation:** [中文](BFR-039-recovery-compaction-append-loss.zh.md)

## Symptom

A real deterministic thread interleaving erases a queued recovery event from both active and processed journals. The real commit recovery gate subsequently passes. Requires enabled recovery outbox and concurrent producer/compactor; D1-only original requests still fail.

## Root Cause

`compact_replayed` read an active JSONL snapshot, built replacement contents,
and later replaced the active file. `append_event` independently appended to
that pathname. An append acknowledged after the compactor took its snapshot
was absent from both the replacement active journal and the processed journal,
so `assert_recovery_drained` could see no blocker for its ordering key.

The failure was local to one outbox filesystem; it did not require two GitHub
runners to share a journal. The original D1-only write still failed. The unsafe
path was recovery-tolerant Dual execution after the blocker disappeared.

## Fix

All supported producers and compactors now acquire one exclusive POSIX
`flock` on the stable `<outbox>.lock` sidecar. Compaction holds that lock across
its snapshot, durable processed append, and active-file replacement, while an
append flushes and `fsync`s its JSONL data before returning success. The stable
sidecar remains locked even though compaction replaces the active pathname.
The module imports `fcntl` only when available: on Windows the same sidecar is
locked with a one-byte `msvcrt` range lock and directory `fsync` is skipped, a
platform with neither lock primitive refuses the append, and the D1 storage
layer that imports this module still loads without `fcntl`.

The regression suite uses deterministic barriers to hold a compactor after its
snapshot and verifies a separate process cannot enter the same outbox critical
section. It also verifies an interrupted active replacement retains the queued
payload and that the existing FIFO, dead-letter, processed-history, and
malformed-line coverage remains green.

## Side Effects

The lock serializes only supported local journal writers; readers retain their
existing complete pre- or post-replacement view. An interruption after the
processed append but before active replacement may leave duplicate processed
history, but it preserves pending active work and never reports that work as
successfully replayed.

## Follow-Up

- [x] Implement and verify the scoped repair tracked in [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285).
- [x] **Post-PR follow-up:** fixing PR [#307](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/307).
