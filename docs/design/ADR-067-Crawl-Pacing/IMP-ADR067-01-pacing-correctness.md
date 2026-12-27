# IMP-ADR067-01: Pacing Correctness

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Status:** Completed (merged 2026-12-26 in TongWu/JAVDB_AutoSpider_CICD#375; Worker part deployed the same day from TongWu/JAVDB_AutoSpider_Proxycoordinator#9)
**Related:** [ADR-067](ADR-067-crawl-pacing.md) (D3, D4, D6, D7)

**Goal:** Only responses from the site can change the pace, the operator brakes work, and the pace is visible. The pace itself does not change.

**Architecture:** Fix each fault where it enters: the `RequestHandler` constructor, the engine's worker setup and loop, `MovieSleepManager`, and the Worker's `/report` handler.

**Tech Stack:** Python 3.11, `curl_cffi>=0.17`, pytest; TypeScript Worker, vitest.

**Spec:** [ADR-067](ADR-067-crawl-pacing.md)

## Global Constraints

- No change to the sleep range, volume anchors or throttle windows in this phase.
- No live JavDB traffic and no coordinator calls in tests.
- Open PRs #369 and #371 also touch `request.py` and `fetch_engine.py`: keep the edits away from their hunks.

## Review Focus

- A brake that is cleared early (`resume`): workers must continue within seconds, not after the original expiry.
- A stop request while paused: the worker must exit, not finish the pause.
- A 503 from the local bypass service: it says nothing about the site and must not add a penalty.
- `curl_cffi` missing altogether: still falls back to `requests`, as today.

## Tasks

### Task 1: Refuse an unsupported impersonation target (D7)

**Files:** `javdb/infra/request.py`, `tests/unit/test_request_handler.py`

- [x] Test: with `Curl.impersonate` patched to return 43, `RequestHandler()` raises `RuntimeError` naming the target and `requirements.txt`; with 0 it builds; with `use_curl_cffi=False` no check runs.
- [x] Add `_require_impersonation_support(target: str) -> None`, the same `ret != 0` test the library uses, and call it before the session is created, outside the existing `try`.

### Task 2: Count only responses from the site (D3, D4)

**Files:** `javdb/infra/request.py`, `tests/unit/test_request_handler.py`; Worker `src/proxy_coordinator.ts`, `test/cf_auto_ban.test.ts`

- [x] Tests, for both the `curl_cffi` and the `requests` path: 429 and 503 log a WARNING with or without `Retry-After` and record one local penalty event; a non-challenge 403 records one; a 404 records none and reports no `failure`; a 503 with `report_health=False` records none.
- [x] `_fetch_direct` is the only place that asks the site directly, so it judges each attempt there (`_note_pushback`). The two `Retry-After` blocks stay as they are.
- [x] These events stay local (`publish_remote=False`): a `cf` report would also feed the Worker's 6-hour auto-ban.
- [x] Worker: `failure` moves only `failureEvents`. Test: four `failure` reports leave `penalty_factor` at 1.0.

Not done here: when a page fails on every route, the bypass fallback still reports a `cf` event for the proxy. The open PR #371 corrects that accounting; doing it here too would only conflict with it.

### Task 3: One penalty per proxy (D3)

**Files:** `javdb/spider/fetch/fetch_engine.py`, `tests/unit/test_engine.py`

- [x] Test: an event on one worker's tracker leaves every other worker's penalty factor at 1.0.
- [x] `sleep.proxy_record(name) -> ProxyRecord` keeps one penalty tracker and the pace figures per proxy for the whole process. A tracker per engine would forget a penalty at every batch of a bulk job, which opens a new engine each time.
- [x] Workers use `proxy_record(<proxy name>).penalty`; delete `_shared_penalty_for_runtime` and the constructor argument.

### Task 4: Working operator brakes (D6)

**Files:** `javdb/spider/runtime/sleep.py`, `javdb/spider/runtime/context.py`, `javdb/spider/fetch/fetch_engine.py`, `tests/unit/test_apply_active_signals.py`, `tests/unit/test_engine.py`, `tests/unit/test_spider_runtime_explicit_callers.py`

**Interfaces:** Produces `MovieSleepManager.pause_remaining() -> float` (seconds; the longer of the manager's own pause and the operator's).

- [x] Tests: a factor of 3 set on the runtime's manager triples the range an engine worker samples; `pause_all` holds a worker; clearing it releases the worker; a stop request ends the hold.
- [x] A worker's manager reads factor and pause from the manager that receives the signals (its runtime's, else the module-level one) at sampling time.
- [x] The engine loop holds before each request, in steps of at most 5 s.
- [x] A runner applies active brakes when it registers, not only on its first heartbeat: a batch can end before that.

### Task 5: Show the pace (D7)

**Files:** `javdb/spider/fetch/fetch_engine.py`, `javdb/spider/runtime/sleep.py`, `javdb/infra/request.py`, `tests/unit/test_engine.py`

- [x] Test: after 10 minutes of work a worker logs one INFO line with pages, seconds per page, penalty, extra lease wait and first-attempt failures by status, then starts a new interval.
- [x] `RequestHandler.first_attempt_failures: Counter` counts by HTTP status, else by exception class.
- [x] A worker that did 10 or more pages since its last line also logs when it ends.

## Verification

- `pytest tests/unit tests/integration tests/smoke`: no failure that `origin/main` does not have.
- Worker: `npm test`, `npm run typecheck`.
