#!/usr/bin/env python3
"""Select impacted tests for GitHub Actions.

The selector is intentionally dependency-free and static: it parses local Python
imports with ``ast`` instead of importing project modules, then supplements that
graph with conservative domain rules for cross-language and runtime behavior.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


REPO_ROOT = Path(__file__).resolve().parents[2]

PYTHON_SOURCE_ROOTS = (
    "javdb",
    "packages",
    "apps",
    "api",
    "scripts",
    "utils",
    "migration",
    "legacy",
)
TOP_LEVEL_PYTHON_FILES = ("pipeline.py", "compat.py")
TEST_ROOTS = ("tests",)
DEDICATED_TEST_PREFIXES = ("tests/native/",)
IGNORED_PARTS = {
    ".git",
    ".pytest_cache",
    "__pycache__",
    "node_modules",
    "target",
}
RUST_ROOT = "javdb/rust_core"
RUST_SRC_ROOT = f"{RUST_ROOT}/src"

SOURCE_CHANGE_LIMIT = 20
SELECTED_TEST_RATIO_LIMIT = 0.50

FORCE_FULL_GLOBS = (
    ".github/actions/**",
    ".github/workflows/**",
    "compat.py",
    "html/**",
    "pytest.ini",
    "requirements.txt",
    "scripts/ci/select_tests.py",
    "tests/conftest.py",
    "tests/**/conftest.py",
)

# Contract guards that must run on every selective build, regardless of impact
# analysis. The ADR-018 query-builder golden is a cheap, DB-free contract check
# for the query-builder surface, so it remains protected independently of the
# path-specific tests selected for a given change. In full-python runs it runs
# with the rest of the suite.
ALWAYS_RUN_TESTS = (
    "tests/unit/test_query_contract_golden.py",
    # .gitattributes is not a Python source, so impact selection cannot see
    # edits to it; this sub-second contract test pins the union-merge set.
    "tests/unit/test_gitattributes_union_merge.py",
)

RUST_ADAPTER_GLOBS = (
    # Phase-1 (ADR-007) distributed the rust_adapter shims into their
    # consumer modules under javdb/spider/, so any change to the Rust
    # crate itself is the canonical trigger now.
    f"{RUST_ROOT}/**",
)
PARSER_PARITY_RUST_WHEEL_GLOBS = (
    "apps/api/parsers/**",
    "javdb/parsing/**",
)
# ADR-041: these unit tests exercise the Rust-Required proxy pool / ban manager
# and import ``javdb.rust_core`` unconditionally. Whenever any of them is
# selected, the Rust wheel MUST be built or collection fails with ImportError
# in a no-wheel CI environment. The build is cached on the Rust src hash, so
# triggering it on a pure-Python change is a cheap cache hit.
RUST_REQUIRED_TEST_FILES = frozenset({
    "tests/unit/test_proxy_pool.py",
    "tests/unit/test_proxy_ban_manager.py",
    "tests/unit/test_sleep_with_coordinator.py",
    "tests/unit/test_rust_utf8_prefix_safety.py",
    # Asserts the Rust extension is active (parity vs the Rust scan primitives),
    # so it must trigger the wheel build even when only Python rclone files change.
    "tests/unit/test_rclone_scan_parity.py",
    # ADR-048 Phase 3: the folder-dedup cascade is Rust-Required — these golden
    # tests call the Rust decision (no Python fallback), so they need the wheel.
    "tests/unit/test_rclone_dedup_golden.py",
})
FALLBACK_TESTS = (
    "tests/unit/test_rust_adapters_fallback.py",
    "tests/unit/test_dedup_checker_rust_adapter.py",
)


@dataclass(frozen=True)
class ImpactRule:
    name: str
    changed: tuple[str, ...]
    tests: tuple[str, ...]


IMPACT_RULES = (
    ImpactRule(
        "api",
        (
            "apps/api/**",
        ),
        (
            "tests/unit/test_api_*.py",
            "tests/unit/test_config_service.py",
            "tests/unit/test_video_code_search.py",
            "tests/integration/test_spider_gateway.py",
        ),
    ),
    ImpactRule(
        "parser-domain",
        (
            "apps/api/parsers/**",
            "javdb/parsing/**",
            "javdb/pipeline/index_selection.py",
            "javdb/spider/contracts.py",
            "javdb/spider/filename_helper.py",
            "javdb/spider/magnet_extractor.py",
            "javdb/spider/parser.py",
            "javdb/spider/url_helper.py",
            f"{RUST_SRC_ROOT}/magnet_extractor.rs",
            f"{RUST_SRC_ROOT}/models.rs",
            f"{RUST_SRC_ROOT}/scraper/**",
            f"{RUST_SRC_ROOT}/url_helper.rs",
        ),
        (
            "tests/unit/test_api_parsers.py",
            "tests/unit/test_api_tag_parser.py",
            "tests/unit/test_api_tag_parser_security.py",
            "tests/unit/test_magnet_extractor.py",
            "tests/unit/test_parser.py",
            "tests/unit/test_video_code_search.py",
            "tests/unit/test_fallback_shape.py",
            "tests/integration/test_spider_gateway.py",
        ),
    ),
    ImpactRule(
        "parser-fixture-corpus",
        (
            "tests/fixtures/parser/**",
        ),
        (
            "tests/unit/test_native_parser_corpus_runner.py",
        ),
    ),
    ImpactRule(
        "db-d1-rollback",
        (
            "apps/cli/db/cleanup_stale_in_progress.py",
            "apps/cli/db/commit_session.py",
            "apps/cli/db/rollback.py",
            "apps/cli/db/sync_d1_to_sqlite.py",
            "javdb/migrations/d1/**",
            "javdb/storage/d1_client.py",
            "javdb/storage/db/**",
            "javdb/storage/dual_connection.py",
            "javdb/storage/repos/**",
            "javdb/storage/rollback/**",
            "javdb/storage/sessions/**",
        ),
        (
            "tests/unit/test_cleanup_stale_in_progress.py",
            "tests/unit/test_d1_dual.py",
            "tests/unit/test_db.py",
            "tests/unit/test_db_write_kill_switch.py",
            "tests/unit/test_reconcile_d1_drift.py",
            "tests/unit/test_rollback*.py",
            "tests/unit/test_sync_d1_to_sqlite.py",
            "tests/integration/test_align_inventory_with_moviehistory.py",
            "tests/integration/test_pipeline.py",
        ),
    ),
    ImpactRule(
        "rclone-qb-pikpak-integrations",
        (
            "apps/cli/amule/**",
            "apps/cli/pikpak/**",
            "apps/cli/qb/file_filter.py",
            "apps/cli/qb/uploader.py",
            "apps/cli/rclone/**",
            "javdb/integrations/amule/**",
            "javdb/integrations/pikpak/**",
            "javdb/integrations/qb/**",
            "javdb/integrations/rclone/**",
            f"{RUST_SRC_ROOT}/dedup_ops.rs",
            f"{RUST_SRC_ROOT}/rclone_ops.rs",
        ),
        (
            "tests/unit/test_amule_integration.py",
            "tests/unit/test_dedup_checker.py",
            "tests/unit/test_dedup_checker_rust_adapter.py",
            "tests/unit/test_ltx_ed2k.py",
            "tests/unit/test_pikpak_bridge.py",
            "tests/unit/test_qb_*.py",
            "tests/unit/test_rclone_*.py",
            "tests/integration/test_align_inventory_with_moviehistory.py",
        ),
    ),
    ImpactRule(
        "spider-runtime",
        (
            "apps/cli/spider.py",
            "javdb/spider/**",
        ),
        (
            "tests/unit/test_detail_runner_movie_claim.py",
            "tests/unit/test_index_parallel.py",
            "tests/unit/test_login.py",
            "tests/unit/test_login_coordinator_park.py",
            "tests/unit/test_movie_claim_auto_toggle.py",
            "tests/unit/test_parallel_login.py",
            "tests/unit/test_runner_heartbeat_dynamic_interval.py",
            "tests/unit/test_setup_movie_claim_client.py",
            "tests/unit/test_sleep*.py",
            "tests/unit/test_spider_self_check.py",
            "tests/smoke/test_spider*.py",
            "tests/integration/test_spider_integration.py",
        ),
    ),
    ImpactRule(
        "ingestion",
        (
            "apps/cli/pipeline.py",
            "javdb/pipeline/**",
        ),
        (
            "tests/unit/test_ingestion_engine.py",
            "tests/smoke/test_spider_detail_runner.py",
            "tests/integration/test_align_inventory_with_moviehistory.py",
        ),
    ),
    ImpactRule(
        "migration",
        (
            "apps/cli/db/migration.py",
            "javdb/migrations/**",
        ),
        (
            "tests/unit/test_migrate_*.py",
            "tests/unit/test_reconcile_d1_drift.py",
            "tests/smoke/test_migrate_to_current.py",
            "tests/integration/test_align_inventory_with_moviehistory.py",
        ),
    ),
    ImpactRule(
        "platform-config-and-clients",
        (
            "config.py.example",
            "javdb/infra/**",
            "javdb/pipeline/service.py",
            "javdb/proxy/**",
            f"{RUST_SRC_ROOT}/proxy/**",
            f"{RUST_SRC_ROOT}/requester/**",
        ),
        (
            "tests/unit/test_config_*.py",
            "tests/unit/test_git_helper.py",
            "tests/unit/test_logging_config.py",
            "tests/unit/test_login_state_client.py",
            "tests/unit/test_movie_claim_client.py",
            "tests/unit/test_path_helper.py",
            "tests/unit/test_pipeline_service.py",
            "tests/unit/test_proxy_*.py",
            "tests/unit/test_qb_config_security.py",
            "tests/unit/test_request_handler.py",
            "tests/unit/test_runner_registry_client.py",
            "tests/unit/test_setup_runner_registry_client.py",
            "tests/integration/test_spider_gateway.py",
        ),
    ),
    ImpactRule(
        "rust-adapters",
        (
            # Phase-1 (ADR-007) inlined the rust adapter shims into their
            # consumers under javdb/spider/, so the only canonical trigger
            # left is the Rust crate itself.
            f"{RUST_ROOT}/**",
        ),
        (
            "tests/unit/test_dedup_checker_rust_adapter.py",
            "tests/unit/test_rust_adapters_fallback.py",
            "tests/integration/test_spider_gateway.py",
        ),
    ),
    ImpactRule(
        "docker-and-entrypoints",
        (
            "apps/cli/**",
            "docker/**",
        ),
        (
            "tests/unit/test_pipeline_service.py",
            "tests/smoke/*.py",
            "tests/integration/test_pipeline.py",
        ),
    ),
)


@dataclass
class ImportGraph:
    module_to_path: dict[str, Path]
    path_to_module: dict[Path, str]
    edges: dict[str, set[str]]
    reverse_edges: dict[str, set[str]]
    parse_errors: dict[str, str] = field(default_factory=dict)


@dataclass
class Selection:
    changed_files: list[str]
    pytest_targets: list[str]
    run_full_python: bool
    run_rust: bool
    rust_full: bool
    rust_test_filters: list[str]
    build_rust_wheel: bool
    run_fallback_tests: bool
    reason: list[str]
    selected_count: int
    total_test_files: int
    docstring_only_files: list[str] = field(default_factory=list)

    @property
    def run_selected_python(self) -> bool:
        return bool(self.pytest_targets) and not self.run_full_python

    def as_dict(self) -> dict[str, object]:
        return {
            "changed_files": self.changed_files,
            "pytest_targets": self.pytest_targets,
            "pytest_targets_shell": " ".join(self.pytest_targets),
            "run_full_python": self.run_full_python,
            "run_selected_python": self.run_selected_python,
            "run_rust": self.run_rust,
            "rust_full": self.rust_full,
            "rust_test_filters": self.rust_test_filters,
            "rust_test_filters_shell": " ".join(self.rust_test_filters),
            "build_rust_wheel": self.build_rust_wheel,
            "run_fallback_tests": self.run_fallback_tests,
            "reason": self.reason,
            "selected_count": self.selected_count,
            "total_test_files": self.total_test_files,
            "docstring_only_files": self.docstring_only_files,
        }


class _DocstringStripper(ast.NodeTransformer):
    """Remove only Python docstrings from an AST.

    Runtime strings such as status values, SQL, regular expressions, URLs,
    and configuration keys are deliberately preserved: changing one can alter
    behavior and must participate in impact selection.
    """

    @staticmethod
    def _strip_body_docstring(node: ast.AST) -> ast.AST:
        body = node.body  # type: ignore[attr-defined]
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            node.body = body[1:]  # type: ignore[attr-defined]
        return node

    def visit_Module(self, node: ast.Module) -> ast.AST:
        self.generic_visit(node)
        return self._strip_body_docstring(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        self.generic_visit(node)
        return self._strip_body_docstring(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        self.generic_visit(node)
        return self._strip_body_docstring(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        self.generic_visit(node)
        return self._strip_body_docstring(node)


def _ast_signature(source: str) -> str | None:
    """Return ``ast.dump`` of *source* with docstrings removed.

    Returns ``None`` on parse failure; callers treat that as a real change.
    """

    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    stripped = _DocstringStripper().visit(tree)
    ast.fix_missing_locations(stripped)
    return ast.dump(stripped, include_attributes=False)


def is_docstring_only_change(path: str, base: str, repo_root: Path) -> bool:
    """Return True if the diff of *path* between *base* and the working tree
    only touches module, class, or function docstrings.

    Conservatively returns False when:

    * *path* is not a Python source file outside ``tests/``;
    * *path* was newly added or deleted in this diff;
    * either side fails to parse;
    * the AST differs anywhere outside a docstring expression.

    The intent is to keep documentation-only commits below
    :data:`SOURCE_CHANGE_LIMIT` so they don't trigger a full test run.
    """

    if not path.endswith(".py") or path.startswith("tests/"):
        return False

    try:
        old_src = subprocess.check_output(
            ["git", "show", f"{base}:{path}"],
            cwd=repo_root,
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        return False  # file added (or moved into this path) in the diff

    abs_path = repo_root / path
    if not abs_path.exists():
        return False  # deleted in the working tree
    try:
        new_src = abs_path.read_text(encoding="utf-8")
    except OSError:
        return False

    old_sig = _ast_signature(old_src)
    new_sig = _ast_signature(new_src)
    if old_sig is None or new_sig is None:
        return False
    return old_sig == new_sig


def relpath(path: Path, repo_root: Path = REPO_ROOT) -> str:
    return path.relative_to(repo_root).as_posix()


def normalize_changed_file(path: str) -> str:
    normalized = path.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def is_ignored(path: Path) -> bool:
    return any(part in IGNORED_PARTS for part in path.parts)


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def is_zero_sha(value: str | None) -> bool:
    return bool(value) and set(value) == {"0"}


def is_test_file(path: str) -> bool:
    name = Path(path).name
    return (
        path.startswith("tests/")
        and not path.startswith(DEDICATED_TEST_PREFIXES)
        and name.startswith("test_")
        and name.endswith(".py")
    )


def iter_python_files(repo_root: Path) -> list[Path]:
    files: list[Path] = []
    for root in PYTHON_SOURCE_ROOTS + TEST_ROOTS:
        base = repo_root / root
        if base.exists():
            files.extend(
                path
                for path in base.rglob("*.py")
                if not is_ignored(path.relative_to(repo_root))
                and not relpath(path, repo_root).startswith(DEDICATED_TEST_PREFIXES)
            )
    for file_name in TOP_LEVEL_PYTHON_FILES:
        path = repo_root / file_name
        if path.exists():
            files.append(path)
    return sorted(set(files))


def iter_test_files(repo_root: Path) -> list[Path]:
    tests_root = repo_root / "tests"
    if not tests_root.exists():
        return []
    return sorted(
        path
        for path in tests_root.rglob("test_*.py")
        if not is_ignored(path.relative_to(repo_root))
        and not relpath(path, repo_root).startswith(DEDICATED_TEST_PREFIXES)
    )


def module_name_for_path(path: Path, repo_root: Path) -> str:
    rel = path.relative_to(repo_root).with_suffix("")
    parts = rel.parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def parse_imports(path: Path) -> tuple[set[str], set[str]]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports: set[str] = set()
    alias_targets: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
            for alias in node.names:
                imports.add(f"{node.module}.{alias.name}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "alias_module":
            if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                alias_targets.add(node.args[1].value)
    return imports, alias_targets


def resolve_local_module(import_name: str, module_to_path: dict[str, Path]) -> str | None:
    parts = import_name.split(".")
    for index in range(len(parts), 0, -1):
        candidate = ".".join(parts[:index])
        if candidate in module_to_path:
            return candidate
    return None


def build_import_graph(repo_root: Path = REPO_ROOT) -> ImportGraph:
    python_files = iter_python_files(repo_root)
    module_to_path: dict[str, Path] = {}
    path_to_module: dict[Path, str] = {}

    for path in python_files:
        module = module_name_for_path(path, repo_root)
        module_to_path[module] = path
        path_to_module[path] = module

    edges: dict[str, set[str]] = defaultdict(set)
    parse_errors: dict[str, str] = {}
    for path in python_files:
        module = path_to_module[path]
        try:
            imports, alias_targets = parse_imports(path)
        except (SyntaxError, UnicodeDecodeError) as exc:
            parse_errors[relpath(path, repo_root)] = str(exc)
            continue

        for import_name in imports | alias_targets:
            resolved = resolve_local_module(import_name, module_to_path)
            if resolved and resolved != module:
                edges[module].add(resolved)

    reverse_edges: dict[str, set[str]] = defaultdict(set)
    for module, dependencies in edges.items():
        for dependency in dependencies:
            reverse_edges[dependency].add(module)

    return ImportGraph(
        module_to_path=module_to_path,
        path_to_module=path_to_module,
        edges=dict(edges),
        reverse_edges=dict(reverse_edges),
        parse_errors=parse_errors,
    )


def test_paths_for_patterns(patterns: Iterable[str], test_files: Iterable[Path], repo_root: Path) -> set[str]:
    selected: set[str] = set()
    relative_tests = {relpath(path, repo_root): path for path in test_files}
    for pattern in patterns:
        for relative_path in relative_tests:
            if fnmatch.fnmatch(relative_path, pattern):
                selected.add(relative_path)
    return selected


def reachable_test_files(module: str, graph: ImportGraph, repo_root: Path) -> set[str]:
    seen: set[str] = set()
    stack = list(graph.reverse_edges.get(module, ()))
    tests: set[str] = set()

    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)

        path = graph.module_to_path.get(current)
        if path is not None:
            relative_path = relpath(path, repo_root)
            if is_test_file(relative_path):
                tests.add(relative_path)

        stack.extend(graph.reverse_edges.get(current, ()))

    return tests


def module_for_changed_path(path: str, graph: ImportGraph, repo_root: Path) -> str | None:
    absolute_path = repo_root / path
    return graph.path_to_module.get(absolute_path)


def rust_filter_for_path(path: str) -> str | None:
    if not path.startswith(f"{RUST_SRC_ROOT}/") or not path.endswith(".rs"):
        return None
    relative = path.removeprefix(f"{RUST_SRC_ROOT}/").removesuffix(".rs")
    if relative == "lib":
        return None
    parts = relative.split("/")
    if parts[-1] == "mod":
        parts = parts[:-1]
    return "::".join(part for part in parts if part)


def is_python_source_change(path: str) -> bool:
    if not path.endswith(".py"):
        return False
    if path.startswith("tests/"):
        return False
    return (
        any(path.startswith(f"{root}/") for root in PYTHON_SOURCE_ROOTS)
        or path in TOP_LEVEL_PYTHON_FILES
    )


def is_rust_source_change(path: str) -> bool:
    return path.startswith(f"{RUST_ROOT}/") and (path.endswith(".rs") or Path(path).name in {"Cargo.toml", "Cargo.lock"})


def is_importable_python_module(path: str) -> bool:
    """True when *path* is a Python file that other modules can import.

    Mirrors the node set of :func:`build_import_graph` (``PYTHON_SOURCE_ROOTS``
    + ``TEST_ROOTS`` + ``TOP_LEVEL_PYTHON_FILES``) minus the ``test_*.py``
    leaves, which nothing imports. Used to decide whether a *deleted* path can
    still be reasoned about through the import graph.
    """

    if not path.endswith(".py") or is_test_file(path):
        return False
    return (
        any(path.startswith(f"{root}/") for root in PYTHON_SOURCE_ROOTS + TEST_ROOTS)
        or path in TOP_LEVEL_PYTHON_FILES
    )


def select_for_changed_files(
    changed_files: Iterable[str],
    repo_root: Path = REPO_ROOT,
    event_name: str = "",
    ref_name: str = "",
    base: str = "",
) -> Selection:
    changed_all = sorted({normalize_changed_file(path) for path in changed_files if normalize_changed_file(path)})

    # When a git base is available, classify docstring-only Python source
    # changes and exclude them from impact analysis. They still surface in
    # `changed_files` for reporting.
    docstring_only: list[str] = []
    if base:
        for path in changed_all:
            if is_python_source_change(path) and is_docstring_only_change(path, base, repo_root):
                docstring_only.append(path)
    docstring_only_set = set(docstring_only)
    changed = [path for path in changed_all if path not in docstring_only_set]

    test_files = iter_test_files(repo_root)
    total_test_files = len(test_files)
    selected_tests: set[str] = set()
    reason: list[str] = []
    run_full_python = False

    if docstring_only:
        sample = ", ".join(docstring_only[:3])
        suffix = f" (+{len(docstring_only) - 3} more)" if len(docstring_only) > 3 else ""
        reason.append(
            f"{len(docstring_only)} file(s) classified as docstring-only "
            f"and excluded from impact analysis: {sample}{suffix}"
        )

    if event_name in {"schedule", "workflow_dispatch"}:
        run_full_python = True
        reason.append(f"{event_name or 'manual'} run uses full Python tests")

    if event_name == "push" and ref_name in {"main", "master"}:
        run_full_python = True
        reason.append(f"push to {ref_name} uses full Python tests")

    if not changed_all and not run_full_python:
        run_full_python = True
        reason.append("no changed files were detected")

    source_change_count = sum(1 for path in changed if is_python_source_change(path) or is_rust_source_change(path))
    if source_change_count > SOURCE_CHANGE_LIMIT:
        run_full_python = True
        reason.append(f"{source_change_count} source files changed, above limit {SOURCE_CHANGE_LIMIT}")

    # Deleted paths reach the selector because ``run_git_diff`` keeps ``D`` in
    # its --diff-filter. They need their own conservative valve: the import
    # graph is built from the *post*-deletion working tree
    # (:func:`build_import_graph`), so a deleted module has no node and no
    # reverse edges — the tests that imported it cannot be discovered, and
    # impact analysis would silently select nothing. A deletion is therefore
    # escalated to a full Python run.
    #
    # Exempt by design:
    # * deleted ``test_*.py`` files — nothing imports them, and the existence
    #   filter on ``selected_targets`` keeps them off the pytest command line;
    # * deleted non-Python files (docs, YAML, SQL, …) — treated exactly as when
    #   they are merely modified (FORCE_FULL_GLOBS / IMPACT_RULES still apply).
    deleted_modules = [
        path
        for path in changed
        if is_importable_python_module(path) and not (repo_root / path).exists()
    ]
    if deleted_modules:
        run_full_python = True
        sample = ", ".join(deleted_modules[:3])
        suffix = f" (+{len(deleted_modules) - 3} more)" if len(deleted_modules) > 3 else ""
        reason.append(
            f"{len(deleted_modules)} deleted Python module(s) require full Python tests "
            f"(consumers are not discoverable from the post-deletion import graph): "
            f"{sample}{suffix}"
        )

    for path in changed:
        if matches_any(path, FORCE_FULL_GLOBS):
            run_full_python = True
            reason.append(f"{path} matches full-test guard")
        elif is_test_file(path):
            selected_tests.add(path)
            reason.append(f"{path} changed directly")

    graph = build_import_graph(repo_root)
    changed_python_modules = {
        module_for_changed_path(path, graph, repo_root)
        for path in changed
        if path.endswith(".py")
    }
    changed_python_modules.discard(None)

    if graph.parse_errors:
        changed_parse_errors = sorted(path for path in changed if path in graph.parse_errors)
        if changed_parse_errors:
            run_full_python = True
            reason.append(f"import graph parse failed for changed files: {', '.join(changed_parse_errors)}")

    for module in sorted(changed_python_modules):
        impacted = reachable_test_files(module, graph, repo_root)
        if impacted:
            selected_tests.update(impacted)
            reason.append(f"{module} impacts {len(impacted)} test file(s)")

    for rule in IMPACT_RULES:
        if any(matches_any(path, rule.changed) for path in changed):
            tests = test_paths_for_patterns(rule.tests, test_files, repo_root)
            if tests:
                selected_tests.update(tests)
                reason.append(f"{rule.name} impact rule added {len(tests)} test file(s)")

    # Force-select low-cost contract guards (ADR-018) on every selective run.
    # A full-Python run clears selected_targets and runs these tests with the
    # rest of the suite instead.
    for path in ALWAYS_RUN_TESTS:
        if path not in selected_tests and (repo_root / path).exists():
            selected_tests.add(path)
            reason.append(f"{path} always runs (contract guard)")

    run_rust = any(is_rust_source_change(path) for path in changed)
    rust_full = any(
        path in {
            f"{RUST_ROOT}/Cargo.lock",
            f"{RUST_ROOT}/Cargo.toml",
            f"{RUST_SRC_ROOT}/lib.rs",
        }
        for path in changed
    )
    rust_test_filters = sorted(
        filter_value
        for filter_value in {rust_filter_for_path(path) for path in changed}
        if filter_value
    )

    run_fallback_tests = (
        run_rust
        or any(matches_any(path, RUST_ADAPTER_GLOBS) for path in changed)
        or any(path in FALLBACK_TESTS for path in changed)
    )
    if run_fallback_tests:
        selected_tests.update(path for path in FALLBACK_TESTS if (repo_root / path).exists())
        reason.append("Rust/fallback paths changed")

    if total_test_files and len(selected_tests) > total_test_files * SELECTED_TEST_RATIO_LIMIT:
        run_full_python = True
        reason.append(
            f"{len(selected_tests)} selected test files exceed {SELECTED_TEST_RATIO_LIMIT:.0%} of {total_test_files}"
        )

    unknown_python_sources = [
        path
        for path in changed
        # Deleted sources are never in the graph; they have their own valve above,
        # so keep this reason for paths that exist but stayed unmapped.
        if is_python_source_change(path)
        and (repo_root / path).exists()
        and module_for_changed_path(path, graph, repo_root) is None
    ]
    if unknown_python_sources:
        run_full_python = True
        reason.append(f"unknown Python source path(s): {', '.join(unknown_python_sources)}")

    build_rust_wheel = (
        run_rust
        or run_full_python
        or any(matches_any(path, RUST_ADAPTER_GLOBS) for path in changed)
        or any(matches_any(path, PARSER_PARITY_RUST_WHEEL_GLOBS) for path in changed)
        # ADR-041: if a Rust-Required proxy test is selected (by any rule), the
        # wheel must be built or the test module fails to import in CI.
        or bool(selected_tests & RUST_REQUIRED_TEST_FILES)
    )
    selected_targets = sorted(path for path in selected_tests if (repo_root / path).exists())

    if run_full_python:
        selected_targets = []

    return Selection(
        changed_files=changed_all,
        pytest_targets=selected_targets,
        run_full_python=run_full_python,
        run_rust=run_rust,
        rust_full=rust_full,
        rust_test_filters=rust_test_filters,
        build_rust_wheel=build_rust_wheel,
        run_fallback_tests=run_fallback_tests,
        reason=reason or ["no impacted tests matched"],
        selected_count=len(selected_tests),
        total_test_files=total_test_files,
        docstring_only_files=docstring_only,
    )


# ``D`` (deleted) is part of the default filter on purpose: a deletion must reach
# ``select_for_changed_files`` so it counts toward SOURCE_CHANGE_LIMIT and trips
# the deleted-module escalation. Dropping it made large refactors (delete + one
# small edit) merge on a 2-file selective run.
def run_git_diff(base: str, head: str, repo_root: Path, diff_filter: str = "ACDMRTUXB") -> list[str]:
    if not base or is_zero_sha(base):
        raise RuntimeError("base revision is missing or is the zero SHA")
    if not head:
        head = "HEAD"
    diff_range = f"{base}...{head}"
    completed = subprocess.run(
        ["git", "diff", "--name-only", f"--diff-filter={diff_filter}", diff_range],
        cwd=repo_root,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


def selection_from_git(
    repo_root: Path,
    event_name: str,
    ref_name: str,
    base: str,
    head: str,
) -> Selection:
    if event_name in {"schedule", "workflow_dispatch"}:
        return select_for_changed_files([], repo_root=repo_root, event_name=event_name, ref_name=ref_name)

    try:
        changed_files = run_git_diff(base=base, head=head or "HEAD", repo_root=repo_root)
    except Exception as exc:  # pragma: no cover - exercised through CLI behavior in CI
        selection = select_for_changed_files([], repo_root=repo_root, event_name=event_name, ref_name=ref_name)
        selection.run_full_python = True
        selection.build_rust_wheel = True
        selection.reason.append(f"git diff failed, using full Python tests: {exc}")
        return selection

    return select_for_changed_files(
        changed_files,
        repo_root=repo_root,
        event_name=event_name,
        ref_name=ref_name,
        base=base,
    )


def write_github_outputs(path: str, selection: Selection) -> None:
    if not path:
        return

    values = selection.as_dict()
    output_values = {
        "changed_files_json": json.dumps(values["changed_files"], sort_keys=True),
        "pytest_targets": values["pytest_targets_shell"],
        "pytest_targets_json": json.dumps(values["pytest_targets"], sort_keys=True),
        "run_full_python": str(values["run_full_python"]).lower(),
        "run_selected_python": str(values["run_selected_python"]).lower(),
        "run_rust": str(values["run_rust"]).lower(),
        "rust_full": str(values["rust_full"]).lower(),
        "rust_test_filters": values["rust_test_filters_shell"],
        "build_rust_wheel": str(values["build_rust_wheel"]).lower(),
        "run_fallback_tests": str(values["run_fallback_tests"]).lower(),
        "reason": "; ".join(selection.reason),
        "selected_count": str(values["selected_count"]),
        "total_test_files": str(values["total_test_files"]),
        "docstring_only_files": " ".join(values["docstring_only_files"]),
        "docstring_only_files_json": json.dumps(values["docstring_only_files"], sort_keys=True),
        "docstring_only_count": str(len(values["docstring_only_files"])),
    }

    with open(path, "a", encoding="utf-8") as handle:
        for key, value in output_values.items():
            handle.write(f"{key}={value}\n")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=str(REPO_ROOT))
    parser.add_argument("--event-name", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    parser.add_argument("--ref-name", default=os.environ.get("GITHUB_REF_NAME", ""))
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--changed-file", action="append", default=[])
    parser.add_argument("--changed-files-json", default="")
    parser.add_argument("--json-output", default="")
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))
    return parser.parse_args(argv)


def changed_files_from_args(args: argparse.Namespace) -> list[str] | None:
    changed: list[str] = []
    changed.extend(args.changed_file)
    if args.changed_files_json:
        parsed = json.loads(args.changed_files_json)
        if not isinstance(parsed, list):
            raise ValueError("--changed-files-json must decode to a list")
        changed.extend(str(item) for item in parsed)
    return changed or None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    repo_root = Path(args.repo_root).resolve()

    explicit_changed_files = changed_files_from_args(args)
    if explicit_changed_files is not None:
        selection = select_for_changed_files(
            explicit_changed_files,
            repo_root=repo_root,
            event_name=args.event_name,
            ref_name=args.ref_name,
        )
    else:
        selection = selection_from_git(
            repo_root=repo_root,
            event_name=args.event_name,
            ref_name=args.ref_name,
            base=args.base,
            head=args.head,
        )

    payload = selection.as_dict()
    print(json.dumps(payload, indent=2, sort_keys=True))
    if args.json_output:
        Path(args.json_output).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    write_github_outputs(args.github_output, selection)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
