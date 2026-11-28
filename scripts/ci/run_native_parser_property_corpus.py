#!/usr/bin/env python3
"""Run ADR-059 properties only after proving the installed native wheel identity."""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib
from importlib.machinery import EXTENSION_SUFFIXES, ExtensionFileLoader
import json
import os
from pathlib import Path
import platform
import sys
import time
from types import BuiltinFunctionType, ModuleType
import zipfile

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINTS = (
    "detect_page_type", "parse_index_page", "parse_detail_page",
    "parse_category_page", "parse_top_page", "parse_tag_page",
)
EXAMPLE_COUNTS = {"pr": 500, "scheduled": 5000}


class NativeProvenanceError(RuntimeError):
    """The requested wheel is not the native module under test."""


def verify_wheel_payload(wheel_path: Path, extension_path: Path) -> str:
    digest = hashlib.sha256(extension_path.read_bytes()).hexdigest()
    try:
        with zipfile.ZipFile(wheel_path) as wheel:
            matches = [name for name in wheel.namelist()
                       if name.startswith("javdb/")
                       and Path(name).name == extension_path.name]
            if len(matches) != 1 or hashlib.sha256(wheel.read(matches[0])).hexdigest() != digest:
                raise NativeProvenanceError("installed extension differs from wheel payload")
    except zipfile.BadZipFile as error:
        raise NativeProvenanceError("invalid wheel payload archive") from error
    return digest


def collect_native_provenance(wheel_path: Path, expected_sha256: str) -> dict:
    if not wheel_path.is_file():
        raise NativeProvenanceError("a real wheel path is required")
    actual = hashlib.sha256(wheel_path.read_bytes()).hexdigest()
    if actual != expected_sha256.lower():
        raise NativeProvenanceError("wheel SHA-256 mismatch")
    try:
        module = importlib.import_module("javdb.rust_core")
    except ImportError as error:
        raise NativeProvenanceError("compiled javdb.rust_core is required") from error
    if type(module) is not ModuleType:
        raise NativeProvenanceError("native module must be ModuleType, not a mock")
    spec = module.__spec__
    if (spec is None or not isinstance(spec.loader, ExtensionFileLoader)
            or not isinstance(module.__loader__, ExtensionFileLoader)):
        raise NativeProvenanceError("native module must use ExtensionFileLoader")
    path = Path(module.__file__ or "").resolve()
    if (not path.is_file() or not any(str(path).endswith(s) for s in EXTENSION_SUFFIXES)
            or not spec.origin or Path(spec.origin).resolve() != path):
        raise NativeProvenanceError("native extension path/spec mismatch")
    for name in ENTRYPOINTS:
        function = getattr(module, name, None)
        if (type(function) is not BuiltinFunctionType
                or function.__self__ is not module
                or function.__module__ != module.__name__):
            raise NativeProvenanceError(f"{name} must be a native callable bound to its module")
    payload_sha = verify_wheel_payload(wheel_path, path)
    return dict(wheel_path=str(wheel_path.resolve()), wheel_sha256=actual,
                extension_path=str(path), extension_sha256=payload_sha,
                loader=type(spec.loader).__name__)


class Tee:
    def __init__(self, terminal, log):
        self.terminal, self.log = terminal, log

    def write(self, value):
        self.terminal.write(value)
        self.log.write(value)
        return len(value)

    def flush(self):
        self.terminal.flush()
        self.log.flush()

    def isatty(self):
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=EXAMPLE_COUNTS, default="pr")
    parser.add_argument("--seed", type=int, default=590298)
    parser.add_argument("--probe-only", action="store_true")
    parser.add_argument("--report", type=Path, default=Path(".native-parser/report.json"))
    parser.add_argument("--replay", type=Path)
    args = parser.parse_args(argv)
    args.report = args.report.resolve()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    report = dict(profile=args.profile, seed=args.seed, python=platform.python_version(),
                  max_examples_per_family=EXAMPLE_COUNTS[args.profile])
    started = time.monotonic()

    def save():
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    try:
        report.update(collect_native_provenance(
            Path(os.environ.get("JAVDB_NATIVE_WHEEL_PATH", "")),
            os.environ.get("JAVDB_NATIVE_WHEEL_SHA256", "")))
    except (NativeProvenanceError, OSError) as error:
        report.update(error=str(error), exit_code=2)
        save()
        print(json.dumps(report), flush=True)
        return 2
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    os.environ.pop("PYTEST_ADDOPTS", None)
    os.environ.pop("PYTEST_PLUGINS", None)
    import hypothesis
    import pytest
    report.update(hypothesis=hypothesis.__version__, pytest=pytest.__version__)
    save()
    print(json.dumps(report), flush=True)
    if args.probe_only:
        report.update(exit_code=0, elapsed_seconds=time.monotonic() - started)
        save()
        return 0
    os.environ["NATIVE_PARSER_CORPUS_PROFILE"] = args.profile
    os.environ["NATIVE_PARSER_ARTIFACT_DIR"] = str(args.report.parent)
    sys.path.insert(0, str(ROOT / "tests/native"))
    import parser_corpus
    test_started = time.monotonic()
    with (args.report.parent / "pytest.log").open("w", encoding="utf-8") as log:
        with redirect_stdout(Tee(sys.stdout, log)), redirect_stderr(Tee(sys.stderr, log)):
            if args.replay:
                case = json.loads(args.replay.read_text(encoding="utf-8"))
                try:
                    parser_corpus.exercise(importlib.import_module("javdb.rust_core"),
                                           case["html"], case["family"], (case["entrypoint"],))
                    code = 0
                except Exception as error:
                    print(f"Replay failed: {error}")
                    code = 1
            else:
                code = int(pytest.main([
                    str(ROOT / "tests/native/test_native_parser_property_corpus.py"),
                    f"--confcutdir={ROOT / 'tests/native'}", "-o", "addopts=",
                    "-p", "hypothesis.extra.pytestplugin", "-m", "native_property",
                    "-v", "--tb=short", f"--hypothesis-seed={args.seed}",
                    f"--junitxml={args.report.parent / 'junit.xml'}",
                ]))
    report.update(exit_code=code, elapsed_seconds=time.monotonic() - test_started,
                  input_sha256=parser_corpus.INPUT_HASH.hexdigest(),
                  calls=dict(parser_corpus.CALLS))
    save()
    print(json.dumps(report), flush=True)
    return code


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
