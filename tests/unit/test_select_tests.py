from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from scripts.ci import select_tests


REPO_ROOT = Path(__file__).resolve().parents[2]
UNIT_TEST_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "unit-tests.yml"


def _workflow_paths(event_name: str) -> tuple[str, ...]:
    """Return the unit-test workflow's positive path filters for one event."""
    workflow = yaml.safe_load(UNIT_TEST_WORKFLOW.read_text(encoding="utf-8"))
    on_block = workflow.get("on") or workflow.get(True) or {}
    return tuple(on_block[event_name]["paths"])


def _github_path_pattern_matches(changed_path: str, pattern: str) -> bool:
    """Match the GitHub path-filter subset used by this workflow.

    GitHub evaluates patterns against the whole repository-relative path:
    ``*`` and ``?`` stay within one path segment while ``**`` may cross
    segment boundaries. The workflow currently contains only literal paths,
    ``*`` and ``**`` patterns, so this intentionally does not claim to be a
    complete replacement for GitHub's general glob grammar.
    """
    regex: list[str] = ["^"]
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            regex.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            regex.append(".*")
            index += 2
        elif pattern[index] == "*":
            regex.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            regex.append("[^/]")
            index += 1
        else:
            regex.append(re.escape(pattern[index]))
            index += 1
    regex.append("$")
    return re.fullmatch("".join(regex), changed_path) is not None


def _github_path_filter_admits(changed_path: str, patterns: tuple[str, ...]) -> bool:
    """Apply GitHub's ordered positive/negative path-filter evaluation."""
    admitted = False
    for raw_pattern in patterns:
        is_negative = raw_pattern.startswith("!")
        pattern = raw_pattern[1:] if is_negative else raw_pattern
        if _github_path_pattern_matches(changed_path, pattern):
            admitted = not is_negative
    return admitted


def _workflow_admits(changed_path: str, event_name: str) -> bool:
    return _github_path_filter_admits(changed_path, _workflow_paths(event_name))


def select(*changed_files: str, event_name: str = "", ref_name: str = "") -> select_tests.Selection:
    return select_tests.select_for_changed_files(
        changed_files,
        repo_root=REPO_ROOT,
        event_name=event_name,
        ref_name=ref_name,
    )


def test_d1_migration_is_admitted_and_routes_to_d1_regressions():
    """A migration-only PR must reach its selector-provided D1 regressions."""
    changed_path = "javdb/migrations/d1/2099_01_01_example.sql"

    assert _workflow_admits(changed_path, "push")
    assert _workflow_admits(changed_path, "pull_request")
    assert _workflow_paths("push") == _workflow_paths("pull_request")

    result = select(changed_path)
    assert result.run_full_python is False
    assert "tests/unit/test_d1_dual.py" in result.pytest_targets
    assert "tests/unit/test_migrate_to_current_lfs_bootstrap.py" in result.pytest_targets


def test_github_path_filter_uses_whole_path_globs_and_ordered_negatives():
    """Mirror the GitHub path-filter behavior the admission boundary needs."""
    nested_workflow = ".github/workflows/nested/WeeklyDedup.yml"

    assert _github_path_filter_admits(nested_workflow, (".github/*",)) is False
    assert _github_path_filter_admits(nested_workflow, (".github/**",)) is True
    assert _github_path_filter_admits("docs/handbook/en/ops/page.md", ("**", "!docs/**")) is False
    assert _github_path_filter_admits(
        "docs/handbook/en/ops/page.md",
        ("**", "!docs/**", "docs/handbook/**"),
    ) is True


def test_workflow_definition_is_admitted_and_forces_full_regressions():
    """A workflow-only change must start CI and run the conservative suite."""
    changed_path = ".github/workflows/WeeklyDedup.yml"

    assert _workflow_admits(changed_path, "push")
    assert _workflow_admits(changed_path, "pull_request")

    result = select(changed_path)
    assert result.run_full_python is True
    assert result.pytest_targets == []


def test_composite_action_is_admitted_and_forces_full_regressions():
    """A composite-action-only change must start CI and run the full suite."""
    changed_path = ".github/actions/ensure-python/action.yml"

    assert _workflow_admits(changed_path, "push")
    assert _workflow_admits(changed_path, "pull_request")

    result = select(changed_path)
    assert result.run_full_python is True
    assert result.pytest_targets == []


def test_gitattributes_is_admitted_and_routes_to_its_contract_guard():
    """An attributes-only change must reach the guard that pins merge rules."""
    changed_path = ".gitattributes"

    assert _workflow_admits(changed_path, "push")
    assert _workflow_admits(changed_path, "pull_request")

    result = select(changed_path)
    assert result.run_full_python is False
    assert result.pytest_targets == [
        "tests/unit/test_gitattributes_union_merge.py",
        "tests/unit/test_query_contract_golden.py",
    ]


def test_ingestion_change_selects_ingestion_tests_without_full_run():
    result = select("javdb/pipeline/engine.py")

    assert result.run_full_python is False
    assert result.run_selected_python is True
    assert "tests/unit/test_ingestion_engine.py" in result.pytest_targets
    assert "tests/smoke/test_spider_detail_runner.py" in result.pytest_targets


def test_api_service_change_selects_api_and_gateway_tests():
    result = select("apps/api/services/explore_service.py")

    assert result.run_full_python is False
    assert "tests/unit/test_api_explore_security.py" in result.pytest_targets
    assert "tests/unit/test_api_explore_proxy_security.py" in result.pytest_targets
    assert "tests/integration/test_spider_gateway.py" in result.pytest_targets


def test_canonical_cli_change_uses_import_graph():
    """A change to one of the canonical apps/cli/ entrypoints should walk the
    import graph and surface the corresponding tests via reverse-deps, not
    just through IMPACT_RULES. ``apps/cli/rclone/manager.py`` (post-ADR-007
    canonical path) replaces the legacy ``scripts/rclone_manager.py`` probe."""
    result = select("apps/cli/rclone/manager.py")

    assert result.run_full_python is False
    assert "tests/unit/test_rclone_manager.py" in result.pytest_targets
    assert any("apps.cli.rclone.manager impacts" in reason for reason in result.reason)


def test_rust_scraper_change_runs_rust_wheel_fallback_and_parser_tests():
    result = select("javdb/rust_core/src/scraper/detail_parser.rs")

    assert result.run_rust is True
    assert result.build_rust_wheel is True
    assert result.run_fallback_tests is True
    assert result.rust_full is False
    assert result.rust_test_filters == ["scraper::detail_parser"]
    assert "tests/unit/test_api_parsers.py" in result.pytest_targets
    assert "tests/unit/test_rust_adapters_fallback.py" in result.pytest_targets


def test_canonical_parser_change_selects_parser_domain_and_rust_wheel():
    result = select("javdb/parsing/fallback/detail_parser.py")

    assert result.run_full_python is False
    assert result.run_selected_python is True
    assert result.build_rust_wheel is True
    assert "tests/unit/test_api_parsers.py" in result.pytest_targets
    assert "tests/unit/test_parser.py" in result.pytest_targets
    assert "tests/unit/test_video_code_search.py" in result.pytest_targets
    assert "tests/unit/test_fallback_shape.py" in result.pytest_targets
    assert any("parser-domain impact rule" in reason for reason in result.reason)


def test_proxy_change_builds_rust_wheel_for_rust_required_tests():
    # ADR-041: the proxy pool is Rust-Required; its tests import javdb.rust_core
    # unconditionally, so selecting them must trigger the wheel build (else CI
    # collection fails with ImportError in a no-wheel environment).
    result = select("javdb/proxy/pool.py")

    assert "tests/unit/test_proxy_pool.py" in result.pytest_targets
    assert result.build_rust_wheel is True


def test_infra_change_selecting_proxy_tests_builds_rust_wheel():
    # The proxy tests are also selected by infra changes (platform-config rule);
    # the wheel must still be built whenever those Rust-Required tests run.
    result = select("javdb/infra/request.py")

    if "tests/unit/test_proxy_pool.py" in result.pytest_targets:
        assert result.build_rust_wheel is True


def test_spider_runtime_change_selecting_sleep_coordinator_builds_rust_wheel():
    # test_sleep_with_coordinator imports RustProxyBanManager directly, so the
    # selective push workflow must install the cached Rust wheel whenever a
    # spider-runtime change selects that test file.
    result = select("javdb/spider/services/content_filter.py")

    assert "tests/unit/test_sleep_with_coordinator.py" in result.pytest_targets
    assert result.build_rust_wheel is True


def test_index_selection_change_selects_parser_domain_tests():
    result = select("javdb/pipeline/index_selection.py")

    assert result.run_full_python is False
    assert result.run_selected_python is True
    assert "tests/unit/test_parser.py" in result.pytest_targets
    assert "tests/unit/test_fallback_shape.py" in result.pytest_targets
    assert any("parser-domain impact rule" in reason for reason in result.reason)


def test_cargo_manifest_change_runs_full_rust_tests():
    result = select("javdb/rust_core/Cargo.toml")

    assert result.run_rust is True
    assert result.rust_full is True
    assert result.build_rust_wheel is True


def test_high_risk_files_force_full_python():
    result = select("pytest.ini")

    assert result.run_full_python is True
    assert result.pytest_targets == []
    assert any("pytest.ini matches full-test guard" in reason for reason in result.reason)


def test_dot_directory_high_risk_path_keeps_leading_dot():
    result = select(".github/workflows/unit-tests.yml")

    assert result.run_full_python is True
    assert result.changed_files == [".github/workflows/unit-tests.yml"]
    assert any(".github/workflows/unit-tests.yml matches full-test guard" in reason for reason in result.reason)


def test_changed_test_file_selects_only_that_file():
    result = select("tests/unit/test_parser.py")

    assert result.run_full_python is False
    # The changed test file plus the always-run contract guards, which are
    # force-selected on every selective build.
    assert result.pytest_targets == [
        "tests/unit/test_gitattributes_union_merge.py",
        "tests/unit/test_parser.py",
        "tests/unit/test_query_contract_golden.py",
    ]


def test_native_utf8_prefix_test_change_builds_rust_wheel():
    result = select("tests/unit/test_rust_utf8_prefix_safety.py")

    assert result.run_full_python is False
    assert "tests/unit/test_rust_utf8_prefix_safety.py" in result.pytest_targets
    assert result.build_rust_wheel is True


def test_native_property_corpus_is_owned_by_dedicated_workflow():
    result = select("tests/native/test_native_parser_property_corpus.py")

    assert result.run_full_python is False
    assert "tests/native/test_native_parser_property_corpus.py" not in result.pytest_targets
    assert all(
        "/native/" not in select_tests.relpath(path, REPO_ROOT)
        for path in select_tests.iter_test_files(REPO_ROOT)
    )


def test_native_property_runner_change_selects_its_unit_contract():
    result = select("scripts/ci/run_native_parser_property_corpus.py")

    assert result.run_full_python is False
    assert "tests/unit/test_native_parser_corpus_runner.py" in result.pytest_targets


def test_parser_fixture_change_selects_native_corpus_contract():
    """Fixture-only corpus edits need the static native workflow contract too."""
    result = select("tests/fixtures/parser/detail_actor_edge_cases.html")

    assert result.run_full_python is False
    assert result.run_selected_python is True
    assert "tests/unit/test_native_parser_corpus_runner.py" in result.pytest_targets
    assert any("parser-fixture-corpus impact rule" in reason for reason in result.reason)


def test_query_contract_golden_always_runs_on_selective_builds():
    """ADR-018: the query-builder Contract Golden is force-selected on every
    selective build as a low-cost query-builder contract guard, independently
    of the path-specific tests selected for a change."""
    # An unrelated source change that selects something specific (not full).
    result = select("javdb/pipeline/engine.py")
    assert result.run_full_python is False
    assert "tests/unit/test_query_contract_golden.py" in result.pytest_targets

    # And when the only change is a covered builder file, the guard is selected.
    builder = select("javdb/storage/repos/sessions_repo.py")
    assert (
        builder.run_full_python is True
        or "tests/unit/test_query_contract_golden.py" in builder.pytest_targets
    )


def test_large_source_diff_forces_full_python():
    changed = [f"packages/python/generated/module_{index}.py" for index in range(select_tests.SOURCE_CHANGE_LIMIT + 1)]
    result = select(*changed)

    assert result.run_full_python is True
    assert any("above limit" in reason for reason in result.reason)


def test_main_push_forces_full_python_guard():
    result = select("packages/python/javdb_ingestion/engine.py", event_name="push", ref_name="main")

    assert result.run_full_python is True
    assert result.build_rust_wheel is True
    assert any("push to main" in reason for reason in result.reason)


@pytest.mark.parametrize(
    ("old_docstring", "new_docstring"),
    [
        (
            "\"\"\"old module documentation\"\"\"\n\n"
            "class Example:\n"
            "    \"\"\"class documentation\"\"\"\n\n"
            "    def value(self):\n"
            "        \"\"\"function documentation\"\"\"\n"
            "        return \"runtime-value\"\n",
            "\"\"\"new module documentation\"\"\"\n\n"
            "class Example:\n"
            "    \"\"\"class documentation\"\"\"\n\n"
            "    def value(self):\n"
            "        \"\"\"function documentation\"\"\"\n"
            "        return \"runtime-value\"\n",
        ),
        (
            "\"\"\"module documentation\"\"\"\n\n"
            "class Example:\n"
            "    \"\"\"old class documentation\"\"\"\n\n"
            "    def value(self):\n"
            "        \"\"\"function documentation\"\"\"\n"
            "        return \"runtime-value\"\n",
            "\"\"\"module documentation\"\"\"\n\n"
            "class Example:\n"
            "    \"\"\"new class documentation\"\"\"\n\n"
            "    def value(self):\n"
            "        \"\"\"function documentation\"\"\"\n"
            "        return \"runtime-value\"\n",
        ),
        (
            "\"\"\"module documentation\"\"\"\n\n"
            "class Example:\n"
            "    \"\"\"class documentation\"\"\"\n\n"
            "    def value(self):\n"
            "        \"\"\"old function documentation\"\"\"\n"
            "        return \"runtime-value\"\n",
            "\"\"\"module documentation\"\"\"\n\n"
            "class Example:\n"
            "    \"\"\"class documentation\"\"\"\n\n"
            "    def value(self):\n"
            "        \"\"\"new function documentation\"\"\"\n"
            "        return \"runtime-value\"\n",
        ),
    ],
)
def test_docstring_changes_are_classified_without_hiding_runtime_strings(
    tmp_path, monkeypatch, old_docstring, new_docstring
):
    """Only module, class, and function docstrings may skip impact analysis."""
    path = "javdb/semantic_docstrings.py"
    source_path = tmp_path / path
    source_path.parent.mkdir(parents=True)
    source_path.write_text(new_docstring, encoding="utf-8")
    monkeypatch.setattr(select_tests.subprocess, "check_output", lambda *args, **kwargs: old_docstring)

    assert select_tests.is_docstring_only_change(path, "base", tmp_path) is True


@pytest.mark.parametrize(
    ("old_source", "new_source"),
    [
        (
            'def accepts(status):\n    return status == "committed"\n',
            'def accepts(status):\n    return status == "failed"\n',
        ),
        (
            'QUERY = "SELECT Id FROM ReportSessions"\n',
            'QUERY = "DELETE FROM ReportSessions"\n',
        ),
        (
            'PATTERN = r"^JAV\\d+$"\n',
            'PATTERN = r"^ABC\\d+$"\n',
        ),
        (
            'CONFIG_KEY = "JAVDB_HISTORY_WRITE_MODE"\n',
            'CONFIG_KEY = "JAVDB_STORAGE_BACKEND"\n',
        ),
    ],
    ids=("status-comparison", "sql", "regex", "config-key"),
)
def test_semantic_string_change_selects_importing_and_domain_tests(
    tmp_path, monkeypatch, old_source, new_source
):
    """Changing a runtime literal must reach reverse dependencies and domain rules."""
    path = "javdb/storage/repos/semantic_strings.py"
    source_path = tmp_path / path
    source_path.parent.mkdir(parents=True)
    source_path.write_text(new_source, encoding="utf-8")

    importing_test = tmp_path / "tests/unit/test_semantic_strings.py"
    importing_test.parent.mkdir(parents=True)
    importing_test.write_text(
        "import javdb.storage.repos.semantic_strings\n\n"
        "def test_value_is_importable():\n"
        "    assert javdb.storage.repos.semantic_strings\n",
        encoding="utf-8",
    )
    for name in (
        "test_cleanup_stale_in_progress.py",
        "test_cleanup_stale_session_audits.py",
        "test_d1_dual.py",
        "test_db.py",
        "test_db_write_kill_switch.py",
        "test_reconcile_d1_drift.py",
    ):
        (tmp_path / "tests/unit" / name).write_text("def test_guard():\n    pass\n", encoding="utf-8")
    for index in range(8):
        (tmp_path / "tests/unit" / f"test_noise_{index}.py").write_text(
            "def test_noise():\n    pass\n", encoding="utf-8"
        )

    monkeypatch.setattr(select_tests.subprocess, "check_output", lambda *args, **kwargs: old_source)
    result = select_tests.select_for_changed_files([path], repo_root=tmp_path, base="base")

    assert result.docstring_only_files == []
    assert result.run_full_python is False
    assert "tests/unit/test_semantic_strings.py" in result.pytest_targets
    assert "tests/unit/test_db.py" in result.pytest_targets
    assert any("javdb.storage.repos.semantic_strings impacts 1 test file(s)" in reason for reason in result.reason)
    assert any("db-d1-rollback impact rule added 6 test file(s)" in reason for reason in result.reason)


def test_ast_signature_detects_real_code_change():
    """Adding a statement, changing an operator, or renaming an identifier
    must surface as different signatures."""
    a = "x = 1\n"
    b = "x = 2\n"
    assert select_tests._ast_signature(a) != select_tests._ast_signature(b)

    c = "def f(x):\n    return x + 1\n"
    d = "def f(x):\n    return x - 1\n"
    assert select_tests._ast_signature(c) != select_tests._ast_signature(d)


def test_docstring_only_changes_skip_impact_analysis(monkeypatch):
    """When a Python source change is classified as docstring-only, it must
    not contribute to source_change_count, not trigger import-graph reverse
    tracking, and not be matched against IMPACT_RULES. The file still shows
    up in `changed_files` and `docstring_only_files` for reporting."""

    docstring_only_paths = {
        f"javdb/storage/file_{i}.py" for i in range(select_tests.SOURCE_CHANGE_LIMIT + 5)
    }

    def fake_filter(path, base, repo_root):  # noqa: ARG001
        return path in docstring_only_paths

    monkeypatch.setattr(select_tests, "is_docstring_only_change", fake_filter)

    result = select_tests.select_for_changed_files(
        sorted(docstring_only_paths),
        repo_root=REPO_ROOT,
        base="fake-base-sha",
    )

    assert result.run_full_python is False, (
        "docstring-only files must not trip SOURCE_CHANGE_LIMIT"
    )
    assert set(result.docstring_only_files) == docstring_only_paths
    assert set(result.changed_files) == docstring_only_paths, (
        "filtered files still surface in changed_files for visibility"
    )
    assert any(
        "docstring-only" in reason for reason in result.reason
    )


def test_git_diff_default_filter_includes_deletions(monkeypatch):
    """``run_git_diff`` must ask git for deleted paths too. Without ``D`` in
    --diff-filter, deletions never reach the selector at all: they count for
    nothing in SOURCE_CHANGE_LIMIT and cannot trip any conservative valve."""

    captured: dict[str, list[str]] = {}

    class _Completed:
        stdout = "javdb/storage/repos/gone_repo.py\njavdb/pipeline/engine.py\n"

    def fake_run(argv, **kwargs):  # noqa: ARG001
        captured["argv"] = argv
        return _Completed()

    monkeypatch.setattr(select_tests.subprocess, "run", fake_run)

    changed = select_tests.run_git_diff(base="base-sha", head="HEAD", repo_root=REPO_ROOT)

    diff_filter = next(
        arg.removeprefix("--diff-filter=")
        for arg in captured["argv"]
        if arg.startswith("--diff-filter=")
    )
    assert "D" in diff_filter, f"deletions are filtered out of git diff: {diff_filter}"
    assert changed == ["javdb/storage/repos/gone_repo.py", "javdb/pipeline/engine.py"]


def test_deleted_python_source_forces_full_python():
    """A deleted Python source (present in the diff, absent from the working
    tree) must escalate to a full run: the import graph is built from the
    post-deletion tree, so the tests that imported it have no edge to follow."""
    result = select("javdb/storage/repos/gone_repo.py")

    assert result.run_full_python is True
    assert result.pytest_targets == []
    assert any("deleted Python module(s)" in reason for reason in result.reason)


def test_deleted_test_helper_forces_full_python():
    """Test-tree helpers (non ``test_*.py`` modules under ``tests/``) are import
    graph nodes too — deleting one hides its consumers just as thoroughly."""
    result = select("tests/harness/gone_helper.py")

    assert result.run_full_python is True
    assert any("deleted Python module(s)" in reason for reason in result.reason)


def test_deleted_sources_count_toward_source_change_limit():
    """Deletions must be counted by ``source_change_count`` — the guard that
    forces a full run on large refactors. Asserted via the ``above limit``
    reason, which is independent of the deleted-module escalation."""
    changed = [
        f"javdb/storage/repos/gone_repo_{index}.py"
        for index in range(select_tests.SOURCE_CHANGE_LIMIT + 1)
    ]
    result = select(*changed)

    assert result.run_full_python is True
    assert any(
        f"{select_tests.SOURCE_CHANGE_LIMIT + 1} source files changed, above limit" in reason
        for reason in result.reason
    )


def test_deleted_test_file_is_not_passed_to_pytest():
    """A deleted test file must never reach the pytest command line (it would
    fail collection with ``file or directory not found``), and it must not
    escalate to a full run either — there is nothing left to execute."""
    result = select("tests/unit/test_gone_thing.py")

    assert result.run_full_python is False
    assert "tests/unit/test_gone_thing.py" not in result.pytest_targets
    assert result.pytest_targets == [
        "tests/unit/test_gitattributes_union_merge.py",
        "tests/unit/test_query_contract_golden.py",
    ]


def test_deleted_non_python_file_does_not_escalate():
    """A deleted doc gets the same treatment as a modified doc: no escalation,
    no extra selection."""
    result = select("docs/handbook/en/ops/gone-page.md")

    assert result.run_full_python is False
    assert not any("deleted Python module(s)" in reason for reason in result.reason)


def test_mass_deletion_plus_leaf_edit_escalates(monkeypatch):
    """End-to-end regression: 24 deleted storage modules plus one edited leaf
    used to yield ``run_full_python=False`` with 2 of ~400 test files selected,
    because git diff never reported the deletions."""

    deleted = [f"javdb/storage/repos/gone_repo_{index}.py" for index in range(24)]

    class _Completed:
        stdout = "\n".join(deleted + ["javdb/pipeline/engine.py"]) + "\n"

    monkeypatch.setattr(select_tests.subprocess, "run", lambda argv, **kwargs: _Completed())
    monkeypatch.setattr(select_tests, "is_docstring_only_change", lambda *args: False)

    selection = select_tests.selection_from_git(
        repo_root=REPO_ROOT,
        event_name="pull_request",
        ref_name="feature-branch",
        base="base-sha",
        head="HEAD",
    )

    assert selection.run_full_python is True
    assert selection.pytest_targets == []
    assert set(deleted).issubset(set(selection.changed_files))


def test_docstring_only_filter_disabled_without_base():
    """No `base` arg (e.g. CLI explicit `--changed-file` mode) leaves the
    classification step a no-op so behaviour matches pre-feature."""
    result = select_tests.select_for_changed_files(
        ["javdb/storage/file.py"],
        repo_root=REPO_ROOT,
        # no base= arg
    )
    assert result.docstring_only_files == []
