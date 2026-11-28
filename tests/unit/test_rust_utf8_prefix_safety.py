"""Native-only regressions for UTF-8-safe bounded parser inspection."""

import importlib
from importlib.machinery import EXTENSION_SUFFIXES, ExtensionFileLoader
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import BuiltinFunctionType, ModuleType
from unittest.mock import MagicMock

import pytest


_NATIVE_ENTRYPOINTS = (
    "detect_page_type",
    "parse_tag_page",
    "parse_category_page",
    "parse_top_page",
)


def _assert_native_extension(rust_core: ModuleType) -> None:
    """Reject metadata-shaped Python substitutes for the PyO3 module."""
    assert type(rust_core) is ModuleType, "native module must be a real module"
    assert rust_core.__file__ is not None
    artifact = Path(rust_core.__file__).resolve()
    assert artifact.is_file()
    assert artifact.suffix in EXTENSION_SUFFIXES
    assert isinstance(rust_core.__loader__, ExtensionFileLoader)
    assert rust_core.__spec__ is not None
    assert isinstance(rust_core.__spec__.loader, ExtensionFileLoader)
    assert rust_core.__spec__.origin is not None
    assert Path(rust_core.__spec__.origin).resolve() == artifact

    for entrypoint_name in _NATIVE_ENTRYPOINTS:
        entrypoint = getattr(rust_core, entrypoint_name, None)
        assert type(entrypoint) is BuiltinFunctionType, (
            f"{entrypoint_name} must be a native callable"
        )
        assert entrypoint.__self__ is rust_core, (
            f"{entrypoint_name} must be a native callable bound to its module"
        )
        assert entrypoint.__module__ == rust_core.__name__


@pytest.mark.parametrize("fake_kind", ["mock", "module"])
def test_native_extension_proof_rejects_forged_module(native_rust_core, fake_kind):
    """Metadata alone must not let a mock stand in for the PyO3 extension."""
    real_extension = native_rust_core
    artifact = Path(real_extension.__file__).resolve()
    loader = ExtensionFileLoader("javdb.rust_core", str(artifact))
    spec = ModuleSpec("javdb.rust_core", loader, origin=str(artifact))
    fake = MagicMock() if fake_kind == "mock" else ModuleType("javdb.rust_core")
    fake.__file__ = str(artifact)
    fake.__loader__ = loader
    fake.__spec__ = spec
    for entrypoint_name in _NATIVE_ENTRYPOINTS:
        entrypoint = (
            MagicMock()
            if fake_kind == "mock"
            else getattr(real_extension, entrypoint_name)
        )
        setattr(fake, entrypoint_name, entrypoint)

    with pytest.raises(AssertionError, match="native (module|callable)"):
        _assert_native_extension(fake)


@pytest.fixture(scope="module")
def native_rust_core():
    try:
        rust_core = importlib.import_module("javdb.rust_core")
    except ImportError as error:
        pytest.fail(f"compiled javdb.rust_core extension is required: {error}")

    _assert_native_extension(rust_core)
    return rust_core


def _boundary_html(boundary: int, marker: str = "中") -> str:
    return " " * (boundary - 1) + marker + '<div class="movie-list"></div>'


@pytest.mark.parametrize("boundary", [3000, 50000])
def test_native_detector_handles_multibyte_prefix_boundary(native_rust_core, boundary):
    assert isinstance(native_rust_core.detect_page_type(_boundary_html(boundary)), str)


@pytest.mark.parametrize("boundary", [3000, 5000])
def test_native_tag_parser_handles_multibyte_prefix_boundary(native_rust_core, boundary):
    result = native_rust_core.parse_tag_page(_boundary_html(boundary))

    assert hasattr(result, "categories")
    assert hasattr(result, "current_selections")


def test_native_detector_keeps_ascii_and_short_input_controls(native_rust_core):
    assert native_rust_core.detect_page_type(_boundary_html(3000, marker="A")) == "index"
    assert native_rust_core.detect_page_type('<div class="movie-list"></div>') == "index"


@pytest.mark.parametrize(
    ("parser_name", "boundary", "shape_attributes"),
    [
        ("parse_category_page", 3000, ("category_type", "category_name")),
        ("parse_top_page", 5000, ("top_type", "period")),
    ],
)
def test_native_entrypoints_keep_result_shapes_at_multibyte_boundaries(
    native_rust_core, parser_name, boundary, shape_attributes
):
    result = getattr(native_rust_core, parser_name)(_boundary_html(boundary))

    for attribute in shape_attributes:
        assert hasattr(result, attribute)


def test_native_extension_is_loaded_from_a_compiled_artifact(native_rust_core):
    assert Path(native_rust_core.__file__).is_file()
