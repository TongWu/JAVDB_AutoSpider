"""Fixtures isolated from the repository-wide pytest configuration for ADR-059."""

from __future__ import annotations

import importlib
import os
from pathlib import Path

import pytest

from scripts.ci.run_native_parser_property_corpus import collect_native_provenance


@pytest.fixture(scope="session")
def native_rust_core():
    """Revalidate wheel/native identity in the process that invokes the corpus."""
    collect_native_provenance(
        Path(os.environ.get("JAVDB_NATIVE_WHEEL_PATH", "")),
        os.environ.get("JAVDB_NATIVE_WHEEL_SHA256", ""),
    )
    return importlib.import_module("javdb.rust_core")
