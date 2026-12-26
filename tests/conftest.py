"""
Pytest configuration and fixtures for JAVDB AutoSpider tests.
"""
import logging
import os
from pathlib import Path
import sqlite3
import sys

# Add project root to path for imports
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
_PROJECT_ROOT = Path(project_root)
# Replayed in order, so the fixture schema is exactly what D1 ends up with.
_ACQUISITION_OUTCOME_MIGRATIONS = (
    _PROJECT_ROOT / "javdb" / "migrations" / "d1" / "2026_05_29_add_acquisition_outcome.sql",
    _PROJECT_ROOT / "javdb" / "migrations" / "d1"
    / "2026_08_09_add_acquisition_state_changed_at.sql",
    _PROJECT_ROOT / "javdb" / "migrations" / "d1"
    / "2026_11_22_acquisition_outcome_offloaded_state.sql",
)
# PikpakHistory shares the operations DB; has_completed_since reads it (BFR-052).
_PIKPAK_HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS PikpakHistory (
    Id INTEGER PRIMARY KEY AUTOINCREMENT, TorrentHash TEXT, TorrentName TEXT,
    Category TEXT, MagnetUri TEXT, DateTimeAddedToQb TEXT,
    DateTimeDeletedFromQb TEXT, DateTimeUploadedToPikpak TEXT,
    TransferStatus TEXT, ErrorMessage TEXT, SessionId TEXT
);
"""

# Mock pikpakapi before any other imports to avoid Python 3.9 compatibility issues
# The pikpakapi library uses `from types import NoneType` which is only available in Python 3.10+
from unittest.mock import MagicMock

# Create mock pikpakapi module
mock_pikpakapi = MagicMock()
mock_pikpakapi.PikPakApi = MagicMock()
sys.modules['pikpakapi'] = mock_pikpakapi

import pytest
import tempfile
import shutil
import javdb.infra.config as _cfg_mod
import javdb.proxy.coordinator.do_client_base as _do_client_base_mod
import javdb.spider.services.dedup_store as _dedup_store_mod
import javdb.storage.db as _db_pkg
import javdb.storage.db._db_connection as _db_conn_mod
import javdb.storage.db._db_history_read as _db_history_read_mod
import javdb.storage.db._db_history_write as _db_history_write_mod
import javdb.storage.db._db_reports as _db_reports_mod
import javdb.storage.db._db_migrations as _db_migrations_mod
import javdb.storage.db._db_operations as _db_operations_mod
import javdb.storage.db._db_rollback as _db_rollback_mod
import javdb.storage.db._db_stats as _db_stats_mod


@pytest.fixture(autouse=True)
def _no_health_backoff(monkeypatch):
    """Failing /health probes retry; don't really sleep between attempts."""
    monkeypatch.setattr(_do_client_base_mod, "_HEALTH_BACKOFF_SEC", 0.0)


@pytest.fixture(autouse=True)
def _forget_proxy_records():
    """Penalties are kept per proxy for the whole process: start every test clean."""
    from javdb.spider.runtime import sleep
    sleep._proxy_records.clear()


@pytest.fixture
def rclone_root_present(monkeypatch):
    """Skip the purge executors' configured-root check (it calls rclone)."""
    import javdb.integrations.rclone.manager.service as rm
    monkeypatch.setattr(rm, "_configured_root_on_remote", lambda *a, **k: True)


@pytest.fixture
def isolated_auth_imports():
    """Restore startup-test reloads without replacing registered dependencies.

    Reload mutates a module's namespace in place; reimport also replaces the
    module cache and its parent-package binding. FastAPI keeps the old callable
    objects, whose globals still point into the original namespace. Restore all
    three, plus the separately cached ephemeral secret, even after failed import.
    """
    import importlib

    auth = importlib.import_module("apps.api.infra.auth")
    parent = importlib.import_module("apps.api.infra")
    namespace = dict(vars(auth))
    parent_auth = parent.auth
    state_name = "apps.api.infra._auth_runtime_state"
    state = sys.modules.get(state_name)
    state_namespace = dict(vars(state)) if state is not None else None
    try:
        yield
    finally:
        vars(auth).clear()
        vars(auth).update(namespace)
        sys.modules["apps.api.infra.auth"] = auth
        parent.auth = parent_auth
        if state is None:
            sys.modules.pop(state_name, None)
        else:
            vars(state).clear()
            vars(state).update(state_namespace)
            sys.modules[state_name] = state


@pytest.fixture(scope="session", autouse=True)
def _disable_git_side_effects():
    """Prevent the test suite from mutating the real repo's git state.

    ``javdb.infra.git_helper.git_commit_and_push`` writes ``git config
    user.name/email`` (local) and creates commits/pushes. Tests that exercise it
    — directly, or by spawning pipeline CLI subprocesses that auto-commit
    logs/reports — would otherwise overwrite the developer's local git identity
    (to the ``config.py`` placeholder) and leave stray ``Auto-commit`` commits on
    the working branch.

    Setting the env var in ``os.environ`` (not via monkeypatch) ensures it is
    inherited by subprocesses spawned during tests (``subprocess.Popen`` in
    ``javdb/pipeline/step_runner.py`` passes no ``env=``, so it inherits the
    parent environment). Tests that genuinely exercise ``git_commit_and_push``
    (with mocked ``subprocess.run``) opt out by deleting the var — see
    ``tests/unit/test_git_helper.py``.
    """
    prior = os.environ.get("JAVDB_DISABLE_GIT_SIDE_EFFECTS")
    os.environ["JAVDB_DISABLE_GIT_SIDE_EFFECTS"] = "1"
    yield
    if prior is None:
        os.environ.pop("JAVDB_DISABLE_GIT_SIDE_EFFECTS", None)
    else:
        os.environ["JAVDB_DISABLE_GIT_SIDE_EFFECTS"] = prior


@pytest.fixture(autouse=True)
def _isolate_sqlite(tmp_path):
    """Give every test a fresh, empty SQLite database.

    All three DB path constants are pointed at the same single file
    so that existing tests (which pass ``_isolate_sqlite`` as an
    explicit ``db_path``) continue to work transparently.

    ``STORAGE_MODE`` defaults to ``'db'`` so that ``init_db`` actually
    creates the schema.
    """
    test_db = str(tmp_path / "test.db")

    orig_db_path = _db_conn_mod.DB_PATH
    orig_history = _db_conn_mod.HISTORY_DB_PATH
    orig_reports = _db_conn_mod.REPORTS_DB_PATH
    orig_operations = _db_conn_mod.OPERATIONS_DB_PATH
    orig_migrations_db_path = _db_migrations_mod.DB_PATH
    orig_migrations_history = _db_migrations_mod.HISTORY_DB_PATH
    orig_migrations_reports = _db_migrations_mod.REPORTS_DB_PATH
    orig_migrations_operations = _db_migrations_mod.OPERATIONS_DB_PATH
    orig_override = _cfg_mod._storage_mode_override
    orig_storage_backend = os.environ.get("STORAGE_BACKEND")

    _db_conn_mod.DB_PATH = test_db
    _cfg_mod._storage_mode_override = 'db'
    # The local config may default to D1/dual, but this fixture promises SQLite.
    os.environ["STORAGE_BACKEND"] = "sqlite"

    # Patch db_connection module paths (used by split db_* modules)
    orig_conn_history = _db_conn_mod.HISTORY_DB_PATH
    orig_conn_reports = _db_conn_mod.REPORTS_DB_PATH
    orig_conn_operations = _db_conn_mod.OPERATIONS_DB_PATH
    _db_conn_mod.HISTORY_DB_PATH = test_db
    _db_conn_mod.REPORTS_DB_PATH = test_db
    _db_conn_mod.OPERATIONS_DB_PATH = test_db
    _db_migrations_mod.DB_PATH = test_db
    _db_migrations_mod.HISTORY_DB_PATH = test_db
    _db_migrations_mod.REPORTS_DB_PATH = test_db
    _db_migrations_mod.OPERATIONS_DB_PATH = test_db

    # Also patch package-level re-exports so callers using
    # ``from javdb.storage.db import HISTORY_DB_PATH`` see the test path.
    _db_pkg.DB_PATH = test_db
    _db_pkg.HISTORY_DB_PATH = test_db
    _db_pkg.REPORTS_DB_PATH = test_db
    _db_pkg.OPERATIONS_DB_PATH = test_db

    # Reset lazy-init sentinels so _ensure_imports() re-caches paths
    _db_history_read_mod._get_db = None
    _db_history_write_mod._get_db = None
    _db_reports_mod._get_db = None
    _db_migrations_mod._get_db = None
    _db_operations_mod._get_db = None
    _db_rollback_mod._get_db = None
    _db_stats_mod._get_db = None

    # Reset dedup_store module-level state
    _dedup_store_mod._db_initialised = False
    _dedup_store_mod._pending_paths_cache = None

    _db_migrations_mod.init_db(test_db)

    yield test_db

    _db_conn_mod.close_db()
    # Reclaim the per-test SQLite files. This fixture is autouse, so without
    # cleanup every test leaves a ~0.6-1.7 MB database (schema + WAL) behind in
    # its tmp_path for the whole session. Across ~5k tests that is several GB,
    # which has filled CI runners mid-run (sqlite3 "database or disk is full").
    # unlink() works even if a stray connection is still open (POSIX), so space
    # is reclaimed regardless. Covers .db plus -wal/-shm/-journal sidecars.
    for leftover in tmp_path.glob("test.db*"):
        try:
            leftover.unlink()
        except OSError:
            pass
    _db_conn_mod.DB_PATH = orig_db_path
    _db_conn_mod.HISTORY_DB_PATH = orig_history
    _db_conn_mod.REPORTS_DB_PATH = orig_reports
    _db_conn_mod.OPERATIONS_DB_PATH = orig_operations
    _db_conn_mod.HISTORY_DB_PATH = orig_conn_history
    _db_conn_mod.REPORTS_DB_PATH = orig_conn_reports
    _db_conn_mod.OPERATIONS_DB_PATH = orig_conn_operations
    _db_migrations_mod.DB_PATH = orig_migrations_db_path
    _db_migrations_mod.HISTORY_DB_PATH = orig_migrations_history
    _db_migrations_mod.REPORTS_DB_PATH = orig_migrations_reports
    _db_migrations_mod.OPERATIONS_DB_PATH = orig_migrations_operations
    _db_pkg.DB_PATH = orig_db_path
    _db_pkg.HISTORY_DB_PATH = orig_conn_history
    _db_pkg.REPORTS_DB_PATH = orig_conn_reports
    _db_pkg.OPERATIONS_DB_PATH = orig_conn_operations
    _cfg_mod._storage_mode_override = orig_override
    if orig_storage_backend is None:
        os.environ.pop("STORAGE_BACKEND", None)
    else:
        os.environ["STORAGE_BACKEND"] = orig_storage_backend


@pytest.fixture(autouse=True)
def _reset_global_sleep_coordinator():
    """Stop the module-global ``movie_sleep_mgr`` leaking a coordinator.

    The no-runtime proxy-pool setup path
    (``_setup_proxy_coordinator_legacy``) injects a live
    ``ProxyCoordinatorClient`` into the module-level ``movie_sleep_mgr``
    singleton and never restores it. A later test that calls
    ``ensure_sleep_runtime`` then copies that stale coordinator into its
    fresh runtime manager (the global is the documented fallback source),
    breaking order-independent assertions such as
    ``test_runtime_proxy_coordinator_injects_runtime_sleep`` — it sees the
    leaked client instead of its own MagicMock.

    Snapshot the coordinator-related fields before each test and restore
    them afterwards so the global never leaks a coordinator between tests.
    Lazy-imported so tests that never touch the spider runtime pay only the
    (cached) import cost.
    """
    from javdb.spider.runtime import sleep as _sleep_mod

    mgr = _sleep_mod.movie_sleep_mgr
    saved = (
        mgr._coordinator,
        mgr._proxy_id,
        mgr._coord_failures,
        mgr._degraded,
    )
    try:
        yield
    finally:
        (
            mgr._coordinator,
            mgr._proxy_id,
            mgr._coord_failures,
            mgr._degraded,
        ) = saved


@pytest.fixture(autouse=True)
def _drop_dead_root_log_handlers() -> None:
    """Drop root-logger handlers leaked from a prior test's closed capture stream.

    ``javdb.infra.logging.setup_logging`` (called by entry points such as
    ``apps.cli.ops.reconcile.main``) installs a console ``StreamHandler`` on the
    ROOT logger bound to the ``sys.stderr`` active at call time. Under pytest that
    stream is the per-test capture buffer; the handler outlives the test (the
    ``_our_handler_present`` early-return means later calls don't rebuild it), so
    once pytest closes that buffer a later test's root-level log write raises
    ``ValueError: I/O operation on closed file``. Python's logging then prints a
    ``--- Logging error ---`` block to the real stderr, breaking assertions like
    ``assert captured.err == ""`` in an order-dependent way.

    Before each test, remove any handler whose underlying stream is *already
    closed*. This touches only dead leaked handlers — never a live handler and
    never pytest's ``caplog`` handler (whose stream is open during the test) — so
    it does not interfere with ``caplog``-based assertions.
    """
    root = logging.getLogger()
    for handler in root.handlers[:]:
        stream = getattr(handler, "stream", None)
        if stream is not None and getattr(stream, "closed", False):
            root.removeHandler(handler)
    # Setup-only fixture (no teardown): cleanup runs before each test, then return.
    return


@pytest.fixture(autouse=True)
def _isolate_d1_circuit_breaker(monkeypatch):
    """Keep the process-global D1 circuit breaker inert + un-leaked per test.

    The breaker (ADR-056) defaults ON in production and lives in a process-global
    registry (``javdb.storage.d1_circuit_breaker._BREAKERS``) keyed by D1 endpoint
    URL, consulted by ``D1AccessPort._post_with_retry``. Left at its production
    default, any test that drives ``_post_with_retry`` through ``trip_threshold``
    consecutive transient 5xx (e.g. the retry-exhaustion cases in
    ``test_d1_port.py``) trips it; the elected prober then sleeps real time every
    ``probe_interval_sec`` up to ``max_open_sec`` (900s default) — hanging the test
    for ~15 min and leaking a tripped breaker into every later test that shares the
    registry.

    Default the breaker OFF for the suite and reset the registry around each test
    so it never trips or leaks. Tests that actually exercise the breaker opt back
    in explicitly and run *after* this (broader-scoped) fixture, so they win:
    ``test_d1_circuit_breaker`` constructs ``D1CircuitBreaker`` instances directly
    with explicit kwargs (env-independent), and the ``test_d1_port_circuit_breaker``
    ``_fresh_breaker`` fixture re-enables the env flag and registers its own
    deterministic breaker. Lazy-imported so tests that never touch D1 pay only the
    cached import cost.
    """
    from javdb.storage import d1_circuit_breaker

    monkeypatch.setenv("D1_CIRCUIT_BREAKER_ENABLED", "false")
    d1_circuit_breaker.reset_circuit_breaker()
    try:
        yield
    finally:
        d1_circuit_breaker.reset_circuit_breaker()


@pytest.fixture
def storage_mode_db(monkeypatch):
    """Force STORAGE_MODE='db' for the test."""
    monkeypatch.setattr(_cfg_mod, 'storage_mode', lambda: 'db')
    monkeypatch.setattr(_cfg_mod, 'use_sqlite', lambda: True)
    monkeypatch.setattr(_cfg_mod, 'use_csv', lambda: False)


@pytest.fixture
def storage_mode_csv(monkeypatch):
    """Force STORAGE_MODE='csv' for the test."""
    monkeypatch.setattr(_cfg_mod, 'storage_mode', lambda: 'csv')
    monkeypatch.setattr(_cfg_mod, 'use_sqlite', lambda: False)
    monkeypatch.setattr(_cfg_mod, 'use_csv', lambda: True)


@pytest.fixture
def storage_mode_duo(monkeypatch):
    """Force STORAGE_MODE='duo' for the test."""
    monkeypatch.setattr(_cfg_mod, 'storage_mode', lambda: 'duo')
    monkeypatch.setattr(_cfg_mod, 'use_sqlite', lambda: True)
    monkeypatch.setattr(_cfg_mod, 'use_csv', lambda: True)


@pytest.fixture
def acquisition_outcome_conn():
    """Create an in-memory AcquisitionOutcome schema from the D1 migration."""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    for migration in _ACQUISITION_OUTCOME_MIGRATIONS:
        conn.executescript(migration.read_text(encoding="utf-8"))
    conn.executescript(_PIKPAK_HISTORY_DDL)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def acquisition_outcome_repo(acquisition_outcome_conn):
    """Return an AcquisitionOutcomeRepo backed by the canonical test schema."""
    from javdb.storage.repos.acquisition_outcome_repo import AcquisitionOutcomeRepo

    return AcquisitionOutcomeRepo(acquisition_outcome_conn)


@pytest.fixture
def temp_dir():
    """Create a temporary directory for test files."""
    temp_path = tempfile.mkdtemp()
    yield temp_path
    # Cleanup after test
    shutil.rmtree(temp_path, ignore_errors=True)


@pytest.fixture
def sample_history_csv(temp_dir):
    """Create a sample history CSV file for testing."""
    history_file = os.path.join(temp_dir, 'parsed_movies_history.csv')
    with open(history_file, 'w', encoding='utf-8-sig', newline='') as f:
        f.write('href,phase,video_code,create_datetime,update_datetime,last_visited_datetime,hacked_subtitle,hacked_no_subtitle,subtitle,no_subtitle\n')
        f.write('/v/ABC-123,1,ABC-123,2024-01-01 10:00:00,2024-01-01 10:00:00,2024-01-01 10:00:00,[2024-01-01]magnet:?xt=urn:btih:abc123,,,\n')
        f.write('/v/DEF-456,2,DEF-456,2024-01-02 10:00:00,2024-01-02 10:00:00,2024-01-02 10:00:00,,,[2024-01-02]magnet:?xt=urn:btih:def456,\n')
    return history_file


@pytest.fixture
def sample_index_html():
    """Return sample index page HTML for testing."""
    return '''
    <html>
    <head><title>JavDB</title></head>
    <body>
        <div class="movie-list h cols-4 vcols-8">
            <div class="item">
                <a class="box" href="/v/ABC-123">
                    <div class="video-title"><strong>ABC-123</strong></div>
                    <div class="tags has-addons">
                        <span class="tag">含中字磁鏈</span>
                        <span class="tag">今日新種</span>
                    </div>
                    <div class="score">
                        <span class="value">4.47分, 由595人評價</span>
                    </div>
                </a>
            </div>
            <div class="item">
                <a class="box" href="/v/DEF-456">
                    <div class="video-title"><strong>DEF-456</strong></div>
                    <div class="tags has-addons">
                        <span class="tag">含磁鏈</span>
                        <span class="tag">今日新種</span>
                    </div>
                    <div class="score">
                        <span class="value">4.52分, 由120人評價</span>
                    </div>
                </a>
            </div>
            <div class="item">
                <a class="box" href="/v/GHI-789">
                    <div class="video-title"><strong>GHI-789</strong></div>
                    <div class="tags has-addons">
                        <span class="tag">含中字磁鏈</span>
                        <span class="tag">昨日新種</span>
                    </div>
                    <div class="score">
                        <span class="value">3.85分, 由50人評價</span>
                    </div>
                </a>
            </div>
        </div>
    </body>
    </html>
    '''


@pytest.fixture
def sample_index_html_with_magnet_tags():
    """Return sample index page HTML with different magnet tag scenarios for testing adhoc magnet filtering."""
    return '''
    <html>
    <head><title>JavDB</title></head>
    <body>
        <div class="movie-list h cols-4 vcols-8">
            <!-- Entry with subtitle magnet tag -->
            <div class="item">
                <a class="box" href="/v/ABC-123">
                    <div class="video-title"><strong>ABC-123</strong></div>
                    <div class="tags has-addons">
                        <span class="tag is-warning">含中字磁鏈</span>
                    </div>
                    <div class="score">
                        <span class="value">4.47分, 由595人評價</span>
                    </div>
                </a>
            </div>
            <!-- Entry with regular magnet tag (no subtitle) -->
            <div class="item">
                <a class="box" href="/v/DEF-456">
                    <div class="video-title"><strong>DEF-456</strong></div>
                    <div class="tags has-addons">
                        <span class="tag is-success">含磁鏈</span>
                    </div>
                    <div class="score">
                        <span class="value">4.52分, 由120人評價</span>
                    </div>
                </a>
            </div>
            <!-- Entry WITHOUT any magnet tag (should be filtered out) -->
            <div class="item">
                <a class="box" href="/v/GHI-789">
                    <div class="video-title"><strong>GHI-789</strong></div>
                    <div class="tags has-addons">
                    </div>
                    <div class="score">
                        <span class="value">4.85分, 由200人評價</span>
                    </div>
                </a>
            </div>
            <!-- Entry with empty tags div (should be filtered out) -->
            <div class="item">
                <a class="box" href="/v/JKL-012">
                    <div class="video-title"><strong>JKL-012</strong></div>
                    <div class="tags has-addons">
                    </div>
                    <div class="score">
                        <span class="value">4.10分, 由80人評價</span>
                    </div>
                </a>
            </div>
        </div>
    </body>
    </html>
    '''


@pytest.fixture
def sample_detail_html():
    """Return sample detail page HTML for testing."""
    return '''
    <html>
    <head><title>ABC-123 Detail</title></head>
    <body>
        <div class="video-meta-panel">
            <div class="panel-block">
                <strong>演員:</strong>
                <span class="value">
                    <a href="/actors/xyz">Sample Actor</a><strong class="symbol female">♀</strong>&nbsp;
                </span>
            </div>
        </div>
        <div id="magnets-content">
            <div class="item columns is-desktop">
                <div class="magnet-name">
                    <a href="magnet:?xt=urn:btih:abc123subtitle">
                        <span class="name">ABC-123-subtitle.torrent</span>
                        <span class="meta">4.94GB, 1個文件</span>
                        <div class="tags">
                            <span class="tag">字幕</span>
                        </div>
                    </a>
                </div>
                <span class="time">2024-01-15</span>
            </div>
            <div class="item columns is-desktop">
                <div class="magnet-name">
                    <a href="magnet:?xt=urn:btih:abc123hacked">
                        <span class="name">ABC-123-UC.torrent</span>
                        <span class="meta">5.2GB, 1個文件</span>
                        <div class="tags">
                            <span class="tag">HD</span>
                        </div>
                    </a>
                </div>
                <span class="time">2024-01-14</span>
            </div>
            <div class="item columns is-desktop">
                <div class="magnet-name">
                    <a href="magnet:?xt=urn:btih:abc123normal">
                        <span class="name">ABC-123.torrent</span>
                        <span class="meta">2.1GB, 1個文件</span>
                        <div class="tags">
                            <span class="tag">HD</span>
                        </div>
                    </a>
                </div>
                <span class="time">2024-01-13</span>
            </div>
        </div>
    </body>
    </html>
    '''


@pytest.fixture
def sample_magnets():
    """Return sample magnet data for testing."""
    return [
        {
            'href': 'magnet:?xt=urn:btih:abc123subtitle',
            'name': 'ABC-123-subtitle.torrent',
            'tags': ['字幕'],
            'size': '4.94GB',
            'timestamp': '2024-01-15'
        },
        {
            'href': 'magnet:?xt=urn:btih:abc123uc',
            'name': 'ABC-123-UC.torrent',
            'tags': ['HD'],
            'size': '5.2GB',
            'timestamp': '2024-01-14'
        },
        {
            'href': 'magnet:?xt=urn:btih:abc123u',
            'name': 'ABC-123-U.torrent',
            'tags': ['HD'],
            'size': '4.8GB',
            'timestamp': '2024-01-13'
        },
        {
            'href': 'magnet:?xt=urn:btih:abc123normal',
            'name': 'ABC-123.torrent',
            'tags': ['HD'],
            'size': '2.1GB',
            'timestamp': '2024-01-12'
        },
        {
            'href': 'magnet:?xt=urn:btih:abc1234k',
            'name': 'ABC-123-4K.torrent',
            'tags': ['4K', 'HD'],
            'size': '8.5GB',
            'timestamp': '2024-01-11'
        }
    ]


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_process_login_ledger():
    """ADR-063 D7: the login ledger is process-wide; isolate every test."""
    from javdb.spider.runtime.login_ledger import PROCESS_LOGIN_LEDGER

    PROCESS_LOGIN_LEDGER.reset()
    yield
    PROCESS_LOGIN_LEDGER.reset()
