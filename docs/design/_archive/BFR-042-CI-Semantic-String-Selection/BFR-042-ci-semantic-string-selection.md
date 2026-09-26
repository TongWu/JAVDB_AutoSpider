# BFR-042: include semantic string changes in affected-test selection

**Status:** Fixed
**Date:** 2026-09-19
**Fixed:** 2026-09-21
**Severity:** Medium (P2)
**Audit item:** B06
**Affected:** `scripts/ci/select_tests.py`
**Tracking issue:** [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288)
**Translation:** [中文](BFR-042-ci-semantic-string-selection.zh.md)

## Symptom

On a selective pull-request or feature-push run with a Git base, changing a
runtime string literal could remove a Python source file from impact analysis.
For example, a status comparison changed from `"committed"` to `"failed"`
would omit tests importing that module and any matching domain safeguards.

## Root Cause

`_StringConstantStripper` replaced every string-valued `ast.Constant` with one
sentinel before comparing base and working-tree AST signatures. The selector
therefore treated status values, SQL statements, regular expressions, URLs,
error messages, and configuration keys as indistinguishable. Its
`docstring_only` classification was then applied before reverse-dependency
traversal and `IMPACT_RULES`, so those safeguards never saw the changed path.

## Fix

Replaced the broad string normalizer with `_DocstringStripper`. It removes only
the first string expression in module, class, synchronous-function, and
asynchronous-function bodies—the AST locations Python recognizes as
docstrings—and preserves every runtime string constant in the signature.
Consequently, a semantic string-only edit remains in `changed`, reaches
import-graph traversal and applicable domain impact rules, while a genuine
docstring-only edit may still avoid an unnecessary full run.

## Verification

`tests/unit/test_select_tests.py` now verifies:

- individual module, class, and function docstring edits remain eligible for
  the narrow optimization;
- status comparison, SQL, regex, and configuration-key edits are not classified
  as docstring-only; and
- each semantic edit selects an importing test and reaches the
  `db-d1-rollback` domain rule.

The focused selector suite passed after the repair. The regression harness uses
a temporary source tree and mocks only `git show` base-blob retrieval, keeping
the selector's AST, import-graph, and domain-rule behavior real.

## Side Effects

String changes previously treated as documentation-only can now select more
tests, which is the intended conservative CI behavior. No production runtime,
database schema, workflow configuration, or external service behavior changes.

## Follow-Up

- [x] Implement and verify the scoped repair tracked in [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288).
- [x] Replace the reservation with a completed bilingual root-cause and fix record.
- [x] **Post-PR follow-up:** fixing PR [#309](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/309).
