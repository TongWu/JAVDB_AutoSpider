#!/usr/bin/env python3
"""Prove ADR-059 rejects fallback/source and forged native-looking modules."""

from __future__ import annotations

import argparse
import importlib.machinery
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ci import run_native_parser_property_corpus as runner  # noqa: E402


def _module(path: Path, *, source: bool) -> ModuleType:
    module = ModuleType("javdb.rust_core")
    loader_type = (
        importlib.machinery.SourceFileLoader
        if source
        else importlib.machinery.ExtensionFileLoader
    )
    loader = loader_type(module.__name__, str(path))
    module.__file__ = str(path)
    module.__loader__ = loader
    module.__spec__ = importlib.machinery.ModuleSpec(
        module.__name__, loader, origin=str(path)
    )
    for name in runner.ENTRYPOINTS:
        setattr(module, name, MagicMock(name=name))
    return module


def assert_injected_substitutions_rejected(
    wheel_path: Path, expected_sha256: str
) -> dict[str, str]:
    """Inject two false-native modules and require provenance to fail closed."""
    original_import = runner.importlib.import_module
    results: dict[str, str] = {}
    try:
        with tempfile.TemporaryDirectory(prefix="native-parser-negative-") as directory:
            root = Path(directory)
            cases = {
                "source": _module(root / "rust_core.py", source=True),
                "forged": _module(root / "rust_core.abi3.so", source=False),
            }
            for module in cases.values():
                Path(module.__file__).write_bytes(b"not a native extension")
            for name, module in cases.items():
                runner.importlib.import_module = lambda _name, value=module: value
                try:
                    runner.collect_native_provenance(wheel_path, expected_sha256)
                except runner.NativeProvenanceError:
                    results[name] = "rejected"
                else:
                    raise AssertionError(f"{name} substitution was accepted")
    finally:
        runner.importlib.import_module = original_import
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wheel",
        type=Path,
        default=Path(os.environ.get("JAVDB_NATIVE_WHEEL_PATH", "")),
    )
    parser.add_argument(
        "--sha256", default=os.environ.get("JAVDB_NATIVE_WHEEL_SHA256", "")
    )
    parser.add_argument("--expect-missing-native", action="store_true")
    args = parser.parse_args(argv)

    if args.expect_missing_native:
        try:
            runner.collect_native_provenance(args.wheel, args.sha256)
        except runner.NativeProvenanceError as error:
            print(json.dumps({"missing_native": "rejected", "reason": str(error)}))
            return 0
        print(json.dumps({"missing_native": "accepted"}))
        return 1

    results = assert_injected_substitutions_rejected(args.wheel, args.sha256)
    provenance = runner.collect_native_provenance(args.wheel, args.sha256)
    print(json.dumps({"negative_gates": results, "positive_probe": provenance}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
