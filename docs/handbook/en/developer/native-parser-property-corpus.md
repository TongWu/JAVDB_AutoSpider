# Native Parser Property Corpus

The ADR-059 corpus exercises the compiled `javdb.rust_core` PyO3 extension at
its six public parser entrypoints. It checks no-panic and public result-shape
contracts for valid Unicode and bounded HTML families; it does not compare Rust
values with the best-effort Python fallback.

## Build and bind the wheel

Build one wheel from the source under test, force-install that exact file, and
export its identity:

```bash
mkdir -p .native-parser/wheels
python -m maturin build --release \
  --manifest-path javdb/rust_core/Cargo.toml \
  --out .native-parser/wheels
python -m pip install --force-reinstall --no-deps \
  .native-parser/wheels/javdb_rust_core-*.whl
export JAVDB_NATIVE_WHEEL_PATH="$PWD/$(find .native-parser/wheels -name '*.whl' -print -quit)"
export JAVDB_NATIVE_WHEEL_SHA256="$(python -c 'import hashlib, os, pathlib; print(hashlib.sha256(pathlib.Path(os.environ["JAVDB_NATIVE_WHEEL_PATH"]).read_bytes()).hexdigest())')"
```

The runner rejects a missing or mismatched wheel, fallback/source module,
forged module or callable, non-extension loader, stale same-version install,
and an installed extension whose bytes differ from the native payload in the
named wheel. A provenance-only check is available before a longer run:

```bash
python scripts/ci/run_native_parser_property_corpus.py \
  --probe-only \
  --report .native-parser/probe/report.json
```

## Run deterministic profiles

The default seed is `590298`. The pull-request profile permits at most 500
generated examples per family; the scheduled profile permits 5,000. Both use
`deadline=None`, shrinking, one reported bug at a time, and six families across
all six entrypoints.

```bash
python scripts/ci/run_native_parser_property_corpus.py \
  --profile pr \
  --seed 590298 \
  --report .native-parser/pr/report.json

python scripts/ci/run_native_parser_property_corpus.py \
  --profile scheduled \
  --seed 590298 \
  --report .native-parser/scheduled/report.json
```

The runner clears ambient pytest options, disables plugin autoload, and uses
`--confcutdir=tests/native`, so repository-wide autouse fixtures cannot alter
the native corpus. Ordinary pytest runs exclude the `native_property` marker;
the dedicated workflow owns this profile.

## Retained evidence and replay

A fixed Hypothesis seed disables its example database. Reproduction therefore
depends on retained artifacts, not `.hypothesis/examples`. On failure the runner
keeps:

- `failing-input.json`, overwritten as shrinking reaches the last minimized
  UTF-8 case;
- `pytest.log`, including the version-bound `@reproduce_failure` blob emitted
  by Hypothesis 6.168.0;
- `junit.xml` and `report.json`, including wheel and installed-extension hashes,
  loader, seed, profile, dependency versions, elapsed time, input digest and
  per-entrypoint call counts.

Replay the portable JSON input against any explicitly bound wheel:

```bash
python scripts/ci/run_native_parser_property_corpus.py \
  --profile pr \
  --replay .native-parser/pr/failing-input.json \
  --report .native-parser/replay/report.json
```

The Hypothesis reproduction blob is tied to the pinned Hypothesis version and
is secondary to JSON replay. Preserve the JSON, log, metadata and wheel
together. When a minimized failure represents a lasting regression, add it as
an explicit example before deleting old CI artifacts.

## CI coverage and limits

`.github/workflows/native-parser-property-corpus.yml` runs the PR profile for
relevant pull requests and main pushes, and the scheduled profile weekly or by
manual selection. It proves that an isolated no-wheel environment and injected
source/forged modules are rejected before the positive native probe, then
uploads the named wheel and all corpus evidence even on failure.

The corpus accepts only valid Python `str` inputs and covers Unicode byte
boundaries, ASCII controls, truncation, encoded attributes, missing nodes and
duplicate nodes. It does not fuzz arbitrary bytes, fetch live-site data, prove
semantic extraction correctness, require exact counts/order/text, compare the
fallback with Rust, or guarantee shrinking after a process crash or CI timeout.
