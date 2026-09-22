# ADR-059: Native Parser Unicode and Property Corpus

**Status:** Accepted — implementation authorized
**Date:** 2026-09-22
**Audit opportunity:** E02
**Tracking issue:** [#298](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/298)
**D1 Write Class:** n/a — test inputs and artifacts are local/CI-only and perform no storage writes
**Related Implementation Plans:** [IMP-ADR059-01](IMP-ADR059-01-native-parser-property-corpus.md)
**Related repair:** [BFR-041](../_archive/BFR-041-Rust-UTF8-Prefix-Panic/BFR-041-rust-utf8-prefix-panic.md) / [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287)
**Translation:** [中文](ADR-059-native-parser-property-corpus.zh.md)

## Context

The production parser is the compiled PyO3 extension `javdb.rust_core`. Existing
fixtures cover examples, and ADR-041 deliberately reduced the pure-Python mirror
to a best-effort, shape-contracted fallback. Neither surface systematically
generates valid Unicode and HTML near the parser's byte-prefix boundaries.

Audit item B05 found four reproducible native panics when a multibyte code point
crossed byte offsets 3,000, 5,000, or 50,000. The inputs were valid Unicode; an
ASCII control returned normally. BFR-041 owns the production repair. This ADR
owns the durable test profile that prevents the same class of native-boundary
failure from returning after that repair lands.

The corpus must prove that it is exercising the compiled extension. Importing
`javdb.parsing` is insufficient because that facade may silently select the
best-effort Python fallback. A Python mock named `javdb.rust_core` is also not
native coverage. A passing corpus without the wheel's identity is therefore an
invalid result.

## Decision

Adopt a deterministic Hypothesis-based corpus at the Python/PyO3 boundary. The
tests import `javdb.rust_core` directly, validate native provenance before
collection, invoke its public parser entrypoints, and assert no panic plus public
result-shape invariants. They never compare Python and Rust values.

### D1. Test the deployed boundary, not only Rust internals

The corpus calls these compiled public entrypoints:

- `detect_page_type`
- `parse_index_page`
- `parse_detail_page`
- `parse_category_page`
- `parse_top_page`
- `parse_tag_page`

This boundary includes Python string conversion, PyO3 argument handling, Rust
parsing, and PyO3 result conversion. Rust unit tests remain useful but cannot
substitute for this contract.

### D2. Generate valid, bounded input families

Hypothesis composes valid Python `str` values from these families:

- two-, three-, and four-byte Unicode code points placed immediately before,
  across, and after 3,000-, 5,000-, and 50,000-byte inspection boundaries;
- truncated but valid string prefixes of representative index, detail, category,
  top, and tag HTML fragments;
- percent-encoded URLs and HTML-entity-encoded attribute values;
- missing nodes and duplicate movie, metadata, tag, actor, and magnet nodes;
- ASCII-only controls at the same sizes and structural positions.

Inputs stay deterministic and credential-free. They contain no fetched or live
site data. The four minimized B05 crossing cases are permanent explicit examples
in addition to generated cases, so cleanup of Hypothesis's cache cannot erase
the original regressions.

### D3. Assert safety and public shape only

Every generated input must return without a native panic. Results must expose
the public types and attributes callers rely on: detector results are strings;
page results expose booleans, strings, and list/dict collections; entries expose
their documented string/list fields; detail results retain the public legacy
accessors and typed collection fields.

The corpus does not assert semantic equality with the pure-Python fallback, exact
movie counts, extracted text, ordering, or normalization. Those assertions would
reintroduce the value-parity maintenance contract removed by ADR-041.

### D4. Make native provenance a hard gate

Before any property runs, the harness must:

1. require a wheel path and expected SHA-256 from the build/install step;
2. recompute and match that wheel digest;
3. import `javdb.rust_core` directly;
4. require `importlib.machinery.ExtensionFileLoader` and a platform extension
   suffix for the loaded module; and
5. match the loaded extension SHA-256 to the native payload inside the wheel and
   require all six callables to be native functions bound to that module; and
6. emit machine-readable wheel path, wheel SHA-256, extension path, loader type,
   profile, seed, and Hypothesis version.

Missing wheels, the Python fallback, source modules, and mocks fail before the
corpus executes. CI contains explicit negative gates demonstrating that both an
uninstalled fallback environment and an injected Python mock are rejected.

### D5. Use replayable profiles with retained shrinking artifacts

The pull-request profile uses a fixed seed and a bounded example count chosen to
finish in about 30 seconds on the self-hosted ARM64 runner. The scheduled profile
uses the same deterministic generator with a larger example count chosen to
finish in about five minutes. Both disable per-example timing deadlines because
runner load must not turn a correct parse into a flaky failure.

Hypothesis shrinking remains enabled with one reported bug at a time. Explicit
seeds disable Hypothesis's example database, so retention does not depend on it.
The harness saves exact UTF-8 failure JSON (updated by the final minimized replay),
pytest logs with `print_blob=True` reproduction blobs, and metadata. `--replay`
runs saved JSON directly; the same source, dependency versions, profile and seed
regenerate the corpus. Promote lasting failures into explicit examples.
Convert PyO3 PanicException into an assertion with its original cause so it can
shrink; process crashes and CI timeouts remain failures without a shrinking promise.
Use `--confcutdir` to isolate project autouse fixtures and validate/call the native
module in the same process.

The budgets bound test execution, not wheel compilation or dependency setup.
Measured runtime is printed so the example counts can be adjusted deliberately
if runner performance changes.

### D6. Keep BFR-041 ownership separate

ADR-059 does not close #287 or mark BFR-041 fixed. Its exact boundary examples
are expected to be RED against the vulnerable native source and GREEN only with
the BFR-041 repair present. Delivery must either follow that repair on `main` or
validate against a candidate containing the independently reviewed BFR change.
The source-valid RED/GREEN record must name the exact source commit and wheel
digest used for each side.

## Alternatives Considered

### Rust `proptest` corpus only

Rejected as the primary profile. It is fast and close to implementation, but it
bypasses the PyO3 conversion and loader boundary that production Python callers
use and cannot prove that CI installed the intended wheel.

### Example fixtures only

Rejected. Fixed regressions are necessary for B05, but examples alone do not
systematically vary Unicode width, byte placement, truncation, encoding, and
node multiplicity or provide shrinking for new failures.

### Python/Rust differential testing

Rejected. The fallback is best-effort under ADR-041; value equality is not a
public contract. Differential assertions would recreate the maintenance lockstep
that ADR-041 intentionally removed.

## Consequences

### Positive

- Production's compiled parser path is exercised through its actual Python API.
- Boundary failures are deterministic, shrinkable, replayable, and attributable
  to an exact wheel.
- Known B05 cases remain permanently visible while generated cases explore nearby
  valid inputs.
- Fallback or mock substitution cannot produce a false green result.

### Negative

- Contributors need a compiled wheel to run this profile locally.
- The scheduled profile consumes roughly five minutes of runner test time in
  addition to wheel setup.
- Hypothesis and failure artifacts add one test dependency and CI plumbing.

### Risks and mitigations

- **Runtime drift:** record elapsed time and tune only the example count, retaining
  the same generators and invariants.
- **Non-replayable CI failure:** publish the seed, profile, dependency versions,
  wheel identity, exact failure inputs, and reproduction logs together.
- **False native claim:** fail on absent/mismatched wheel provenance, non-extension
  loaders, source-module mocks, and facade/fallback imports.
- **Stale build cache:** bind the wheel-cache key to Rust sources/manifests,
  maturin metadata and package-layout inputs, plus the composite build recipe;
  version the key when this binding expands, and pin the contract in a unit test.
- **Scope collision with BFR-041:** keep its source repair, BFR status, and issue
  closure in #287; ADR-059 supplies the independent persistent corpus.

## Implementation Roadmap

| Phase | IMP | Ships | Deferred |
| --- | --- | --- | --- |
| Phase 1 — Native corpus | [IMP-ADR059-01](IMP-ADR059-01-native-parser-property-corpus.md) | Hypothesis dependency; provenance guard and metadata report; explicit B05 examples; generated public-shape corpus; PR and scheduled CI profiles; fallback/mock negative gates; paired replay handbook page | Semantic parser correctness properties beyond public shape; live-site corpora; Python/Rust value parity |

## References

- [Issue #298](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/298)
- [BFR-041](../_archive/BFR-041-Rust-UTF8-Prefix-Panic/BFR-041-rust-utf8-prefix-panic.md)
- [ADR-041 — Rust Core Fallback Policy](../_archive/ADR-041-Rust-Fallback-Policy/ADR-041-rust-fallback-policy.md)
- [ADR-037 — Deterministic Pipeline Test Harness](../_archive/ADR-037-Pipeline-Test-Harness/ADR-037-deterministic-pipeline-test-harness.md)

## Status Log

- 2026-09-19: Number reserved from audit opportunity E02; no design accepted.
- 2026-09-22: Accepted the deterministic Python/PyO3 boundary corpus, native
  provenance gate, replay/artifact contract, and bounded PR/scheduled profiles.
- 2026-09-22: Implemented the accepted corpus, dedicated CI and paired replay
  guide on the issue branch. The ADR remains Accepted pending integration.
- 2026-09-22: Bound the cached wheel key to the maturin metadata, package layout
  and composite build recipe after review found that payload provenance alone
  could accept a self-consistent stale wheel.
