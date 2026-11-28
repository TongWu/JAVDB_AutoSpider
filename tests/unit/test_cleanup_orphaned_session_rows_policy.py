"""Keep the D1 orphan-cleanup provenance inventory tied to rollback policy."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path


def test_cleanup_exclusion_inventory_matches_rollback_preservation_policy(monkeypatch):
    fake_config = types.SimpleNamespace(
        CLOUDFLARE_ACCOUNT_ID="account",
        CLOUDFLARE_API_TOKEN="token",
        D1_HISTORY_DB_ID="history",
        D1_REPORTS_DB_ID="reports",
        D1_OPERATIONS_DB_ID="operations",
    )
    monkeypatch.setitem(sys.modules, "config", fake_config)
    path = Path(__file__).resolve().parents[2] / "javdb/migrations/tools/cleanup_orphaned_session_rows.py"
    spec = importlib.util.spec_from_file_location("cleanup_orphaned_policy_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    module._assert_exclusion_matches_rollback_policy()
