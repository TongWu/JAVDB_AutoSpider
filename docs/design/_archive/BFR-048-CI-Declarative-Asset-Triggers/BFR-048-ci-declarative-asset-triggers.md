# BFR-048: trigger regression tests for declarative asset changes

**Status:** Fixed — [PR #312](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/312)
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B12
**Affected:** [.github/workflows/unit-tests.yml:20](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/.github/workflows/unit-tests.yml#L20)
**Tracking issue:** [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294)
**Translation:** [中文](BFR-048-ci-declarative-asset-triggers.zh.md)

## Symptom

Static trigger analysis: isolated D1 SQL, most workflow/action YAML, and .gitattributes changes do not start the unit-test workflow. Selector rules cannot help an unstarted workflow. The separate migration header check is narrower.

## Root Cause

The unit-test workflow used positive `paths` allowlists for both `push` and
`pull_request`, but they named only selected actions and `unit-tests.yml`.
An isolated D1 migration, another workflow, another composite action, or
`.gitattributes` therefore did not admit the workflow at all. The impact
selector's existing D1 rules and `.gitattributes` contract guard run only
after admission, so they could not recover the skipped workflow.

## Fix

Commit `86ac6177343fff3976a55cd270a72e06de630c57` adds
`javdb/migrations/d1/**`, `.github/workflows/**`, `.github/actions/**`, and
`.gitattributes` to both workflow admission lists. It broadens the existing
full-test selector guards to all workflow and composite-action definitions;
D1 migrations retain their existing targeted D1 and migration regressions,
and `.gitattributes` retains its lightweight contract guard.

## Verification

`tests/unit/test_select_tests.py` now parses the real workflow path filters,
asserts D1 migration admission for both `push` and `pull_request`, and pins
the intended equality of those event path lists. Its admission oracle applies
the required GitHub whole-path `*`/`**` behavior and ordered negative-pattern
semantics before invoking the real selector for isolated representatives of
all four asset classes. The focused regression and existing high-risk guard
run passed with `7 passed, 25 deselected`; PyYAML parsed the workflow with
identical `push` and `pull_request` filters, and actionlint passed when
excluding the pre-existing `SC2086` finding in the unchanged `PYTEST_TARGETS`
shell line.

## Side Effects

Workflow and composite-action-only changes now conservatively run the full
Python suite. D1 migration-only changes continue to select their existing
D1/migration coverage, `.gitattributes` changes continue to run its contract
guard, and unrelated documentation-only changes remain outside the admission
list. No runtime, CLI, configuration, or workflow-dispatch input changed.

## Follow-Up

- [x] Fixing PR: [#312](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/312) (Fixes [#294](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/294)).
