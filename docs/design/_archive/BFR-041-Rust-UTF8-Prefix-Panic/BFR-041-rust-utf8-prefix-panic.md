# BFR-041: avoid native panics when UTF-8 crosses prefix boundaries

**Status:** Fixed — [PR #305](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/305) is open
**Date:** 2026-09-19
**Fixed:** 2026-09-21
**Severity:** High (P1)
**Audit item:** B05
**Affected:** `javdb/rust_core/src/scraper/common.rs`, `javdb/rust_core/src/scraper/tag_parser.rs`, `javdb/rust_core/src/scraper/index_parser.rs`
**Tracking issue:** [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287)
**Translation:** [中文](BFR-041-rust-utf8-prefix-panic.zh.md)

## Symptom

Valid HTML with a multibyte character starting one byte before a bounded inspection limit raised a PyO3 `PanicException`. The audited native cases were `detect_page_type` at byte offsets 3000 and 50000, and `parse_tag_page` at 3000 and 5000; `parse_category_page` could expose the detector panic and `parse_top_page` contained an additional unsafe 5000-byte prefix. `PanicException` derives from `BaseException`, so ordinary Python `except Exception` handlers do not catch it.

## Root Cause

The Rust parser used direct string slices such as `&html_content[..3000]`. Rust string indices are byte offsets and must fall on UTF-8 character boundaries; a boundary inside a Chinese or Japanese character therefore panicked before parsing could return a normal result.

## Fix

Added `bounded_prefix`, which keeps the existing byte cap while moving a non-boundary cap back to the preceding UTF-8 character boundary. The helper now serves both detector prefixes, both tag URL-extraction prefixes, and the top-page period prefix; public PyO3 entrypoints and result shapes are unchanged. This is a native-safety repair only: it preserves ADR-041's Rust-first, shape-contracted fallback policy and does not restore Python/Rust value parity.

## Verification

- RED: `pytest tests/unit/test_rust_utf8_prefix_safety.py -q` against the pre-fix compiled extension failed in all four audited cases with `PanicException: byte index ... is not a char boundary`; the category and top entrypoint tests also reproduced their respective paths.
- GREEN: `maturin develop --release` rebuilt the extension, then `pytest tests/unit/test_rust_utf8_prefix_safety.py tests/unit/test_rust_movie_index_entry.py tests/unit/test_fallback_shape.py -q` passed 19 tests, including two forged-module/native-identity negative controls. The verification process printed `RUST_PARSERS_AVAILABLE=True` and the workspace `javdb/rust_core/python/javdb/rust_core.abi3.so` path, proving the compiled extension rather than a Python fallback was exercised.
- `cargo test --manifest-path javdb/rust_core/Cargo.toml` passed 56 Rust tests; `git diff --check` was clean; the parser scan found no remaining direct `&html_content[..3000|5000|50000]` slices.

## Side Effects

When a byte cap would split a multibyte character, inspection now ends before that incomplete character, so it can inspect up to two fewer bytes for a three-byte UTF-8 character. This is the only intentional semantic change and retains bounded inspection without invalid string slicing; ASCII and shorter-input controls retain their existing results.

## Follow-Up

- [x] **Fixing PR:** [#305](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/305). Publication bookkeeping is complete; no code repair remains.
