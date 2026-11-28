# Native Parser Property Corpus Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task in the dispatched worktree. Steps use checkbox syntax for tracking.

**Status:** Implemented and locally verified — pending integration
**Related:** [ADR-059](ADR-059-native-parser-property-corpus.md)
**Goal:** Exercise the compiled PyO3 parser with replayable Unicode/HTML properties and fail closed on fallback or mock substitution.
**Architecture:** A runner validates wheel/native payload identity and invokes isolated pytest in the same process. Six generated families call six public entrypoints, checking shapes only. Exact failing JSON, reproduction logs and provenance accompany CI artifacts.
**Tech Stack:** Python >=3.9 (CI 3.12), pytest, Hypothesis 6.168.0, maturin/PyO3, GitHub Actions.

## Global Constraints

- Six entrypoints: detect_page_type, parse_index_page, parse_detail_page, parse_category_page, parse_top_page, parse_tag_page.
- Valid Unicode only; 2/3/4-byte characters before/across/after 3000/5000/50000-byte boundaries; ASCII controls, truncation, encoded attributes, missing and duplicate nodes.
- No Python/Rust value parity or production parser changes.
- Fixed default seed 590298; PR target ~30 seconds, scheduled target ~300 seconds excluding setup. Bounded example counts, no per-example deadline, shrinking enabled.
- Wheel path/SHA, installed payload SHA/path/loader, seed/profile/dependency versions and runtime are recorded.
- The wheel-cache key binds Rust sources/manifests, maturin metadata and package-layout inputs, plus the composite build recipe; cache-key coverage is unit-tested.
- Seed mode disables the Hypothesis database. Retain JSON inputs and final replay plus pytest blob/log instead; `--replay PATH` invokes saved input.
- BFR-041 is independently on current main 5469702f. Build RED from parent c99fe8f7 and GREEN from 5469702f with the identical corpus.
- Coordinator accepted the database/provenance/isolation correction on 2026-09-22 before implementation.

## Task 1: Native provenance and runner

**Files:** Create `scripts/ci/run_native_parser_property_corpus.py`, `tests/unit/test_native_parser_corpus_runner.py`; modify `.github/actions/install-rust-wheel/action.yml`.
**Interface:** `collect_native_provenance(wheel_path: Path, expected_sha256: str) -> dict`; `main(argv=None) -> int`; `--profile`, `--seed`, `--probe-only`, `--report`, `--replay`.

- [x] Write rejecting tests before runner implementation:

```python
def test_digest_mismatch(tmp_path):
    wheel = tmp_path / "native.whl"
    wheel.write_bytes(b"wheel")
    with pytest.raises(runner.NativeProvenanceError, match="SHA-256"):
        runner.collect_native_provenance(wheel, "0" * 64)
```

Include missing wheel, source loader, forged ModuleType and MagicMock, mismatched native wheel payload, replaced Python entrypoints, and acceptance of the actual installed extension.
- [x] Run `python -m pytest --confcutdir=tests/unit tests/unit/test_native_parser_corpus_runner.py`; record missing-runner RED.
- [x] Implement provenance: wheel SHA first; exact ModuleType, ExtensionFileLoader/spec/origin/suffix; six BuiltinFunctionType callables bound to module; ZIP payload SHA equals installed file SHA. Reject every mismatch with `NativeProvenanceError`.
- [x] Implement CLI: write report before tests, clear ambient pytest options/plugin autoload, use `pytest.main` with `--confcutdir=tests/native`, `-o addopts=`, `-m native_property`, explicit Hypothesis plugin and seed; update exit/runtime in report. Corpus fixture repeats provenance before invocation.
- [x] Export the unique staged wheel path and SHA through installer outputs and GITHUB_ENV; force reinstall to avoid same-version stale installs.
- [x] Re-run unit tests and native probe; commit this slice with Conventional Commits.

## Task 2: Source-valid property corpus

**Files:** Create `tests/native/test_native_parser_property_corpus.py`, `tests/native/parser_corpus.py`; modify `requirements.txt`, `pytest.ini`.
**Interface:** `assert_public_shape(name, result)`, `exercise(native, html, family, entrypoints=ENTRYPOINTS)`; exact failure JSON includes entrypoint/html/family; runner replay uses the same exercise function.

- [x] Add pinned Hypothesis test dependency and `native_property` marker excluded by default. Delay native import until fixture setup so ordinary deselection is safe.
- [x] Add four explicit B05 crossings (detector 3000/50000 and tag 3000/5000) plus a deterministic width/placement/boundary matrix.
- [x] Run against the vulnerable wheel and record native PanicException RED. No import/collection failure counts as source RED.
- [x] Add public shape assertions for page collections, movie fields, tag selections/options and detail links/actors/magnets/legacy accessors, including nested types. Never require exact counts or extracted values.
- [x] Add six parametrized families with `@given(data=st.data())`: Unicode boundaries; ASCII controls; truncated index/detail/category/top/tag HTML; encoded URL/entity attributes; independently missing nodes; duplicated movie/metadata/tag/actor/magnet nodes. Every family calls all six entrypoints.
- [x] Set `deadline=None`, `database=None`, explicit/generate/shrink phases, `report_multiple_bugs=False`, `print_blob=True`. Catch only PyO3 PanicException from BaseException, convert to AssertionError and persist exact JSON; normal shape/parse exceptions also persist and fail.
- [x] Run identical corpus on current-source wheel for GREEN; run two same-seed replays and compare input digest/count. Measure PR and scheduled runtimes and adjust example counts only.
- [x] Verify shrinking on vulnerable source and direct JSON replay. Record exact source/wheel hashes and retained artifacts.

## Task 3: CI and negative gates

**Files:** Create `.github/workflows/native-parser-property-corpus.yml`, `scripts/ci/check_native_parser_negative_gates.py`; modify `scripts/ci/select_tests.py`, `tests/unit/test_select_tests.py`.
**Interface:** dedicated workflow invokes native runner after installation, negative-gate script expects provenance rejection and fails on accidental acceptance.

- [x] Add selector test: native-only test files are owned by dedicated workflow and excluded from ordinary Python test enumeration; runner changes select its unit test. Run RED, then amend selector enumeration.
- [x] Use isolated venvs for the no-wheel fallback and native environments. Build/install current wheel and supply its real identity to both probes; fallback gate must fail on absent native loader, not missing metadata.
- [x] Negative-gate helper injects both a Python source stand-in and forged native-looking ModuleType/MagicMock, requiring provenance errors. Positive probe verifies actual native load after negative tests restore state.
- [x] PR/main push trigger relevant Rust/parser/harness/CI/dependency paths; weekly cron/manual choose scheduled. Pin action revisions consistently with existing workflows and use self-hosted ARM64.
- [x] Upload wheel plus report, JSON failures, JUnit/pytest logs with `always()`, hidden files enabled; record bounded job timeout distinct from corpus budget.
- [x] Parse workflow YAML, run selector/guard tests and execute native/fallback/mocked gates locally.
- [x] Version the wheel-cache key and bind `pyproject.toml`, package-layout inputs and the installer recipe after review identified stale-wheel false-green risk; add a regression contract.

## Task 4: Replay guide and delivery

**Files:** Create paired `docs/handbook/{en,zh}/developer/native-parser-property-corpus.md`; update `docs/README.md`, `scripts/ci/wiki_mapping.json`, both ADR languages and this IMP.

- [x] Document build/install, wheel SHA exports, fixed seed, both profiles, exact `--replay` command, pinned version/blob semantics, no-database seed mode, known limits and promotion to explicit examples.
- [x] Add developer navigation and wiki mapping; check local links and matching heading structure. No README usage changes are needed.
- [x] Run focused unit/selector/parser tests, native PR/scheduled/replay and negative gates, `git diff --check`, source/wheel identity and clean scope checks.
- [x] Mark delivery status accurately; retain Accepted ADR until integration (no premature archive). Record completed implementation/evidence in status log and IMP.
- [x] Commit, push branch only, verify remote OID. Do not open/merge PR or close issue.
- [x] Write task-16-report.md at the coordinator-specified absolute path with source-valid evidence, exact commands/hashes/exits/runtime, changed files and remaining integration actions; send worker_done exactly once after final inbox check.
