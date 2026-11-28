"""Fail-closed provenance contracts; positive coverage lives in the native job."""
import hashlib
import importlib.machinery
import math
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock
import zipfile

import pytest

from scripts.ci import run_native_parser_property_corpus as runner


REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def wheel(tmp_path):
    path = tmp_path / "native.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("javdb/rust_core.abi3.so", b"compiled payload")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_missing_wheel_is_rejected(tmp_path):
    with pytest.raises(runner.NativeProvenanceError, match="wheel"):
        runner.collect_native_provenance(tmp_path / "absent.whl", "0" * 64)


def test_digest_mismatch_is_rejected(wheel):
    with pytest.raises(runner.NativeProvenanceError, match="SHA-256"):
        runner.collect_native_provenance(wheel[0], "0" * 64)


def test_no_native_module_is_rejected(monkeypatch, wheel):
    def missing(name):
        raise ImportError("no compiled module")
    monkeypatch.setattr(runner.importlib, "import_module", missing)
    with pytest.raises(runner.NativeProvenanceError, match="compiled"):
        runner.collect_native_provenance(*wheel)


@pytest.mark.parametrize("kind", ["source", "mock", "forged", "borrowed"])
def test_substitutions_are_rejected(monkeypatch, tmp_path, wheel, kind):
    module = MagicMock() if kind == "mock" else ModuleType("javdb.rust_core")
    if kind == "mock":
        module.__name__ = "javdb.rust_core"
    path = tmp_path / "rust_core.abi3.so"
    path.write_bytes(b"compiled payload")
    loader = importlib.machinery.ExtensionFileLoader(module.__name__, str(path))
    if kind == "source":
        loader = importlib.machinery.SourceFileLoader(module.__name__, str(path))
    module.__file__ = str(path)
    module.__loader__ = loader
    module.__spec__ = importlib.machinery.ModuleSpec(module.__name__, loader, origin=str(path))
    for name in runner.ENTRYPOINTS:
        setattr(module, name, math.sin if kind == "borrowed" else lambda html: None)
    monkeypatch.setattr(runner.importlib, "import_module", lambda name: module)
    with pytest.raises(runner.NativeProvenanceError, match="native|ExtensionFileLoader"):
        runner.collect_native_provenance(*wheel)


def test_wheel_payload_must_match_loaded_extension(tmp_path):
    extension = tmp_path / "rust_core.abi3.so"
    extension.write_bytes(b"stale native binary")
    wheel = tmp_path / "native.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("javdb/rust_core.abi3.so", b"current native binary")
    with pytest.raises(runner.NativeProvenanceError, match="payload"):
        runner.verify_wheel_payload(wheel, extension)


def test_matching_wheel_payload_is_accepted(tmp_path):
    extension = tmp_path / "rust_core.abi3.so"
    extension.write_bytes(b"current native binary")
    wheel = tmp_path / "native.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("javdb/rust_core.abi3.so", extension.read_bytes())
    assert runner.verify_wheel_payload(wheel, extension) == hashlib.sha256(
        extension.read_bytes()
    ).hexdigest()


def test_probe_failure_has_nonzero_exit_and_durable_report(tmp_path, monkeypatch):
    import json
    monkeypatch.delenv("JAVDB_NATIVE_WHEEL_PATH", raising=False)
    monkeypatch.delenv("JAVDB_NATIVE_WHEEL_SHA256", raising=False)
    report = tmp_path / "report.json"
    assert runner.main(["--probe-only", "--report", str(report)]) == 2
    assert "wheel" in json.loads(report.read_text())["error"]


def test_wheel_installer_exports_exact_identity_and_forces_reinstall():
    action = (REPO_ROOT / ".github/actions/install-rust-wheel/action.yml").read_text(
        encoding="utf-8"
    )

    assert "wheel-path:" in action
    assert "wheel-sha256:" in action
    assert "JAVDB_NATIVE_WHEEL_PATH" in action
    assert "JAVDB_NATIVE_WHEEL_SHA256" in action
    assert "--force-reinstall --no-deps" in action


def test_wheel_cache_key_binds_maturin_metadata_and_build_recipe():
    action = (REPO_ROOT / ".github/actions/install-rust-wheel/action.yml").read_text(
        encoding="utf-8"
    )

    assert "rust-wheel-v3-" in action
    assert "javdb/rust_core/pyproject.toml" in action
    assert "javdb/rust_core/python/**" in action
    assert ".github/actions/install-rust-wheel/action.yml" in action


def test_negative_gate_helper_rejects_source_and_forged_modules(wheel):
    from scripts.ci import check_native_parser_negative_gates as gates

    results = gates.assert_injected_substitutions_rejected(*wheel)

    assert results == {"source": "rejected", "forged": "rejected"}


def test_native_property_workflow_is_bounded_isolated_and_retains_artifacts():
    import yaml

    workflow_path = REPO_ROOT / ".github/workflows/native-parser-property-corpus.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    text = workflow_path.read_text(encoding="utf-8")
    job = workflow[True]["workflow_dispatch"]
    native_job = workflow["jobs"]["native-property"]

    assert job["inputs"]["profile"]["options"] == ["pr", "scheduled"]
    assert native_job["timeout-minutes"] == 45
    assert "python -m venv" in text
    assert "--expect-missing-native" in text
    assert "check_native_parser_negative_gates.py" in text
    assert "include-hidden-files: true" in text
    assert "if: always()" in text


@pytest.mark.parametrize(
    ("workflow_name", "event_name"),
    [
        ("native-parser-property-corpus.yml", "pull_request"),
        ("native-parser-property-corpus.yml", "push"),
        ("unit-tests.yml", "pull_request"),
        ("unit-tests.yml", "push"),
    ],
)
def test_parser_fixture_changes_trigger_required_workflow_lanes(workflow_name, event_name):
    """Fixture-only parser corpus updates must not bypass either CI boundary."""
    import yaml

    workflow_path = REPO_ROOT / ".github/workflows" / workflow_name
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))

    assert "tests/fixtures/parser/**" in workflow[True][event_name]["paths"]
