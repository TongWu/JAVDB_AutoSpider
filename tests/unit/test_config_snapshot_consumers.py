"""Consumer provenance must be measured, and observation failure must not stop jobs."""
import importlib
import json
import logging
import pytest
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_api_cli_and_launch_values_are_independent(monkeypatch):
    from apps.api.services import config_service
    from javdb.infra import config
    monkeypatch.setattr(config, '_config_module', SimpleNamespace(PAGE_END=3))
    monkeypatch.setattr(config_service.importlib, 'import_module', lambda _: SimpleNamespace(PAGE_END=8))
    monkeypatch.setattr(config_service, 'load_store', lambda: {'PAGE_END': 9})
    assert config.cfg('PAGE_END', 1) == 3
    assert hasattr(config, 'observed_config_fields'), 'cfg must expose real redacted observations'
    fields = config.observed_config_fields()
    assert {'key': 'PAGE_END', 'source': 'config_module', 'present': True, 'sensitive': False, 'value': 3} in fields
    values, sources = config_service.load_runtime_config_with_sources()
    assert values['PAGE_END'] == 9 and sources['PAGE_END'] == 'override_store'


def test_cfg_different_caller_defaults_remain_distinct(monkeypatch):
    from javdb.infra import config
    monkeypatch.setattr(config, '_config_module', None)
    assert config.cfg('PAGE_END', 2) == 2
    assert config.cfg('PAGE_END', 6) == 6
    assert hasattr(config, 'observed_config_fields')
    fields = config.observed_config_fields()
    assert {2, 6} <= {f['value'] for f in fields if f['key'] == 'PAGE_END' and f['source'] == 'default'}
    config.cfg('QB_PASSWORD', 'secret-canary')
    assert 'secret-canary' not in json.dumps(config.observed_config_fields())


def test_api_child_cfg_observes_the_explicit_override_store(monkeypatch, tmp_path):
    """An API-launched child reads saved overrides itself; its evidence says so."""
    from javdb.infra import config
    from javdb.infra.api_config_store import make_store
    store = tmp_path / 'api_config_store.json'
    store.write_text(json.dumps(make_store({'PAGE_END': 7}, {})), encoding='utf-8')
    monkeypatch.setattr(config, '_config_module', SimpleNamespace(PAGE_END=3))
    monkeypatch.setenv('JAVDB_API_CONFIG_STORE_PATH', str(store))
    config._reset_api_override_snapshot_for_tests()
    try:
        assert config.cfg_with_source('PAGE_END', 1) == (7, 'override_store')
        assert config.cfg_with_source('PAGE_START', 2) == (2, 'default')
        fields = config.observed_config_fields()
    finally:
        config._reset_api_override_snapshot_for_tests()
    assert {'key': 'PAGE_END', 'source': 'override_store', 'present': True, 'sensitive': False, 'value': 7} in fields


def test_failed_d1_capture_records_unavailable_without_secret_error(monkeypatch, caplog, tmp_path):
    capture = importlib.import_module('javdb.infra.config_snapshot_capture')
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    monkeypatch.setattr(capture, 'open_snapshot_connection', lambda: (_ for _ in ()).throw(RuntimeError('secret-canary')))
    with caplog.at_level(logging.ERROR):
        result = capture.capture('job-a', 'api_process', lambda: [])
    assert result['status'] == 'snapshot_unavailable'
    assert result['digest'] is None and result['snapshot'] is None
    assert 'snapshot_unavailable' in caplog.text and 'secret-canary' not in caplog.text
    events = (tmp_path / 'D1/config_snapshot_events.jsonl').read_text()
    assert 'snapshot_unavailable' in events and 'secret-canary' not in events


def test_redaction_and_alert_failure_cannot_escape_capture(monkeypatch):
    capture = importlib.import_module('javdb.infra.config_snapshot_capture')
    monkeypatch.setattr(capture, 'alert_unavailable', lambda: (_ for _ in ()).throw(OSError()))
    result = capture.capture('job-a', 'api_process', lambda: (_ for _ in ()).throw(ValueError('secret-canary')))
    assert result['status'] == 'snapshot_unavailable'


def test_kill_switch_never_constructs_d1_or_emits_an_error(monkeypatch, caplog, capsys, tmp_path):
    capture = importlib.import_module('javdb.infra.config_snapshot_capture')
    monkeypatch.setenv('JAVDB_FORBID_DB_WRITES', '1')
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    monkeypatch.setattr(capture, 'open_snapshot_connection', lambda **kwargs: (_ for _ in ()).throw(AssertionError('D1 contacted')))
    with caplog.at_level(logging.ERROR):
        result = capture.capture('job-a', 'api_process', lambda: [])
        cli = capture.capture_cli_start({'end_page': 12})
    assert result['status'] == 'snapshot_unavailable'
    assert result['reason'] == 'writes_forbidden'
    assert {(row['status'], row['reason']) for row in cli['consumers']} == {('snapshot_unavailable', 'writes_forbidden')}
    assert 'config_snapshot snapshot_unavailable' not in caplog.text
    assert '::error::config_snapshot snapshot_unavailable' not in capsys.readouterr().out
    assert not (tmp_path / 'D1/config_snapshot_events.jsonl').exists()


def test_child_consumes_identity_and_observes_actual_options(monkeypatch):
    capture = importlib.import_module('javdb.infra.config_snapshot_capture')
    monkeypatch.setenv('JAVDB_CONFIG_SNAPSHOT_JOB_ID', 'job-parent')
    calls = []
    def record(job_id, consumers):
        calls.append((job_id, [(consumer, builder() if builder else None) for consumer, builder in consumers]))
        return [{'status': 'captured'} for _consumer in consumers]
    monkeypatch.setattr(capture, 'capture_many', record)
    result = capture.capture_cli_start({'end_page': 12, 'url': 'https://secret-canary/'})
    assert result['job_id'] == 'job-parent'
    # The API parent owns api_process for its ID; the child never writes it.
    assert [consumer for consumer, _fields in calls[0][1]] == ['cli_accessor', 'launched_job']
    fields = calls[0][1][1][1]
    assert next(f for f in fields if f['key'] == 'END_PAGE')['value'] == 12
    assert 'secret-canary' not in json.dumps(fields)
    import os
    assert 'JAVDB_CONFIG_SNAPSHOT_JOB_ID' not in os.environ
    standalone = capture.capture_cli_start({})
    assert standalone['job_id'] != 'job-parent' and calls[1][0] == standalone['job_id']
    assert [consumer for consumer, _fields in calls[1][1]] == ['api_process', 'cli_accessor', 'launched_job']
    assert calls[1][1][0][1] is None


def _cli_snapshot_store(monkeypatch):
    """Route CLI capture and admin history reads to one real SQL test double."""
    from apps.api.services import config_snapshots
    from javdb.infra import config_snapshot_capture
    from tests.unit.test_config_snapshots import connection

    sqlite = connection()
    opens, batches, closes = [], [], []
    class Adapter:
        execute = sqlite.execute
        def batch_execute(self, statements):
            batches.append(statements)
            return [sqlite.execute(sql, params) for sql, params in statements]
        def close(self):
            closes.append(True)
    def open_connection(*, batch_limit=1):
        opens.append(batch_limit)
        return Adapter()
    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', open_connection)
    monkeypatch.setattr(config_snapshots, 'open_snapshot_connection', open_connection)
    return opens, batches, closes


def test_standalone_cli_retains_unobservable_api_process_in_one_batch(monkeypatch):
    """No parent API exists, so history must not report api_process evidence as lost."""
    from apps.api.services import config_snapshots
    from javdb.infra import config_snapshot_capture
    opens, batches, closes = _cli_snapshot_store(monkeypatch)
    monkeypatch.delenv('JAVDB_CONFIG_SNAPSHOT_JOB_ID', raising=False)
    result = config_snapshot_capture.capture_cli_start({'end_page': 12})
    assert result['job_id'].startswith('cli-')
    # One bounded D1 request replaces three serial insert/readback round trips.
    assert opens == [6] and len(batches) == 1 and len(batches[0]) == 6 and closes == [True]
    history = config_snapshots.get_job_snapshots(result['job_id'])['consumers']
    assert [(row['consumer'], row['status'], row['reason']) for row in history] == [
        ('api_process', 'unobservable', 'not_observed_in_this_process'),
        ('cli_accessor', 'captured', None),
        ('launched_job', 'captured', None),
    ]


def test_inherited_child_keeps_parent_api_evidence_without_false_alert(monkeypatch, caplog, tmp_path):
    """An unconditional child api_process write conflicts with the parent's captured row."""
    from apps.api.services import config_snapshots
    from javdb.infra import config_snapshot_capture
    opens, batches, closes = _cli_snapshot_store(monkeypatch)
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    parent = config_snapshot_capture.capture('job-parent', 'api_process', lambda: [])
    assert parent['status'] == 'captured'
    monkeypatch.setenv('JAVDB_CONFIG_SNAPSHOT_JOB_ID', 'job-parent')
    with caplog.at_level(logging.ERROR):
        result = config_snapshot_capture.capture_cli_start({'end_page': 12})
    assert result['job_id'] == 'job-parent'
    assert [(row['consumer'], row['status']) for row in result['consumers']] == [
        ('cli_accessor', 'captured'), ('launched_job', 'captured'),
    ]
    assert 'snapshot_unavailable' not in caplog.text
    assert not (tmp_path / 'D1/config_snapshot_events.jsonl').exists()
    assert opens[1:] == [4] and len(batches) == 1 and len(batches[0]) == 4 and closes == [True, True]
    history = config_snapshots.get_job_snapshots('job-parent')['consumers']
    assert history[0] == parent
    assert [row['status'] for row in history[1:]] == ['captured', 'captured']


def test_synchronous_python_routes_exclude_remote_receipt_nulls():
    """Removing this route setting leaks fake remote receipts as JSON nulls."""
    from apps.api.schemas.config_snapshots import RemoteJobReceipt
    from apps.api.services.runtime import app
    from tests.api_route_helpers import iter_effective_routes

    sync_paths = {
        '/api/ops/qb/filter-small',
        '/api/ops/rclone/run',
        '/api/ops/cleanup/stale-sessions',
        '/api/sessions/{session_id}/rollback',
        '/api/onboarding/test',
    }
    # Newer FastAPI lists included routers lazily in app.routes; walk the
    # effective routes and discover every Python route typed with the receipt.
    routes = [route for route in iter_effective_routes(app)
              if RemoteJobReceipt in getattr(getattr(route, 'response_model', None), '__mro__', ())]
    assert {route.path for route in routes} == sync_paths
    assert all(route.response_model_exclude_none for route in routes)


def test_admin_routes_and_missing_evidence(monkeypatch):
    from apps.api.routers.config import router
    from apps.api.infra.auth import _require_auth
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert client.get('/api/config/consumers').status_code == 401
    app.dependency_overrides[_require_auth] = lambda: {'sub': 'reader', 'role': 'readonly'}
    assert client.get('/api/config/consumers').status_code == 403
    app.dependency_overrides[_require_auth] = lambda: {'sub': 'admin', 'role': 'admin'}
    service = importlib.import_module('apps.api.services.config_snapshots')
    monkeypatch.setattr(service, 'read_retained', lambda _: [])
    response = client.get('/api/config/job-snapshots/job-a')
    assert response.status_code == 200
    body = response.json()
    assert len(body['consumers']) == 3
    assert all(c['status'] == 'snapshot_unavailable' and c['digest'] is None for c in body['consumers'])
    assert client.get('/api/config/job-snapshots/not%20valid').status_code == 422


def test_parent_spawn_survives_unavailable_snapshot_and_passes_identity(monkeypatch, tmp_path):
    from apps.api.services import task_service
    service = importlib.import_module('apps.api.services.config_snapshots')
    monkeypatch.setattr(service, 'capture_api_start', lambda _: {'status': 'snapshot_unavailable'})
    monkeypatch.setattr(task_service.context, 'RESOLVED_JOB_LOG_DIR', tmp_path)
    launches = []
    def popen(cmd, **kwargs):
        launches.append(kwargs)
        return SimpleNamespace(pid=123, poll=lambda: None)
    monkeypatch.setattr(task_service.subprocess, 'Popen', popen)
    result = task_service._spawn_job('daily', ['python3', '-u', '-m', 'apps.cli.pipeline', '--dry-run'])
    assert result['status'] == 'queued'
    assert launches[0]['env']['JAVDB_CONFIG_SNAPSHOT_JOB_ID'] == result['job_id']
    assert task_service._read_job_meta(result['job_id'])['config_snapshot_status'] == 'snapshot_unavailable'
    task_service.JOBS.pop(result['job_id'])


def test_cleanup_cli_respects_dry_run_and_kill_switch(monkeypatch, capsys):
    module = importlib.import_module('apps.cli.db.cleanup_config_snapshots')
    from tests.unit.test_config_snapshots import connection, core, STAMP
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo
    conn = connection()
    ConfigSnapshotRepo(conn).insert('job-old', core().build_snapshot('api_process', [], STAMP))
    class Adapter:
        execute = conn.execute
        def close(self):
            pass
    monkeypatch.setattr(module, 'open_snapshot_connection', Adapter)
    monkeypatch.setattr('javdb.storage.repos.config_snapshot_repo.time.time', lambda: 2000000000)
    assert module.main([]) == 0
    assert '1' in capsys.readouterr().out
    assert conn.execute('SELECT COUNT(*) FROM ConfigSnapshots').fetchone()[0] == 1
    monkeypatch.setenv('JAVDB_FORBID_DB_WRITES', '1')
    assert module.main(['--apply']) == 1
    assert conn.execute('SELECT COUNT(*) FROM ConfigSnapshots').fetchone()[0] == 1
    monkeypatch.delenv('JAVDB_FORBID_DB_WRITES')
    assert module.main(['--apply']) == 0
    assert conn.execute('SELECT COUNT(*) FROM ConfigSnapshots').fetchone()[0] == 0


def test_spider_start_hook_captures_resolved_options_before_work(monkeypatch):
    from javdb.spider.app import run_service
    from javdb.infra import config_snapshot_capture
    events = []
    monkeypatch.setattr(run_service, 'parse_arguments', lambda: SimpleNamespace(end_page=12, start_page=2))
    monkeypatch.setattr(config_snapshot_capture, 'capture_cli_start', lambda options: events.append(('snapshot', options)))
    monkeypatch.setattr(run_service, 'run_spider', lambda options: events.append(('run', options)) or SimpleNamespace(exit_code=0))
    assert run_service.main() is None
    assert [event[0] for event in events] == ['snapshot', 'run']
    assert events[0][1]['end_page'] == events[1][1].end_page == 12


def test_real_d1_port_rejects_queued_acknowledgements(monkeypatch):
    from javdb.infra.config_snapshot_capture import open_snapshot_connection
    from javdb.storage import d1_client, d1_port
    monkeypatch.setattr(d1_client, 'get_d1_account_id', lambda: 'test-account')
    monkeypatch.setattr(d1_client, 'get_d1_database_id', lambda _: 'test-db')
    monkeypatch.setattr(d1_client, 'get_d1_api_token', lambda: 'test-token')
    monkeypatch.setattr(d1_port.D1AccessPort, 'execute', lambda *a, **kw: [d1_client.D1Cursor({}, queued=True)])
    conn = open_snapshot_connection()
    import pytest
    try:
        with pytest.raises(RuntimeError, match='not acknowledged'):
            conn.execute('SELECT 1')
    finally:
        conn.close()


def test_completed_local_metadata_preserves_snapshot_status(monkeypatch, tmp_path):
    from apps.api.services import task_service
    from apps.api.services import config_snapshots
    monkeypatch.setattr(config_snapshots, 'capture_api_start', lambda _: {'status': 'snapshot_unavailable'})
    monkeypatch.setattr(task_service.context, 'RESOLVED_JOB_LOG_DIR', tmp_path)
    monkeypatch.setattr(task_service.subprocess, 'Popen', lambda *a, **kw: SimpleNamespace(pid=123, poll=lambda: 0))
    job = task_service._spawn_job('daily', ['python3', '-u', '-m', 'apps.cli.pipeline', '--dry-run'])
    task_service._get_job(job['job_id'])
    assert task_service._read_job_meta(job['job_id'])['config_snapshot_status'] == 'snapshot_unavailable'
    task_service.JOBS.pop(job['job_id'], None)


def test_generic_remote_dispatch_has_identity_before_launch_and_typed_receipt(monkeypatch):
    from apps.api.routers import gh_actions
    from apps.api.schemas.gh_actions import DispatchRequest
    from apps.api.services import config_snapshots
    events = []
    monkeypatch.setattr(config_snapshots, 'capture_remote_start', lambda job_id, identity: events.append(('snapshot', job_id)) or 'snapshot_unavailable')
    def dispatch(**kwargs):
        assert events and events[0][0] == 'snapshot'
        events.append(('dispatch', kwargs))
    monkeypatch.setattr(gh_actions, '_get_gh_client', lambda identity: SimpleNamespace(dispatch_workflow=dispatch, close=lambda: None))
    receipt = gh_actions.dispatch_run(DispatchRequest(workflow_id=123), {'role':'admin'})
    assert receipt.job_id == events[0][1]
    assert receipt.config_snapshot_status == 'snapshot_unavailable'
    assert receipt.dispatched


def test_remote_dispatch_config_error_leaves_no_orphan_snapshot(monkeypatch):
    """A 503 never returns job_id, so capturing first retains unreachable evidence."""
    from fastapi import HTTPException
    from apps.api.routers import gh_actions
    from apps.api.schemas.gh_actions import DispatchRequest
    from javdb.infra import config, config_snapshot_capture
    from tests.unit.test_config_snapshots import connection

    monkeypatch.setattr(config, '_config_module', None)
    monkeypatch.delenv('GH_ACTIONS_REPO', raising=False)
    sqlite = connection()
    class Adapter:
        def batch_execute(self, statements):
            return [sqlite.execute(sql, params) for sql, params in statements]
        def close(self): pass
    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', lambda **_: Adapter())
    with pytest.raises(HTTPException) as raised:
        gh_actions.dispatch_run(DispatchRequest(workflow_id=123), {'role': 'admin'})
    assert raised.value.status_code == 503
    assert sqlite.execute('SELECT COUNT(*) FROM ConfigSnapshots').fetchone()[0] == 0


def test_remote_capture_persists_unknown_consumers_and_sanitizes_failure(monkeypatch, tmp_path, caplog):
    from javdb.integrations.gh_actions.client import resolve_dispatch_identity
    from tests.unit.test_config_snapshots import connection
    from apps.api.services import config_snapshots
    from javdb.infra import config_snapshot_capture
    conn = connection()
    class Adapter:
        execute = conn.execute
        def batch_execute(self, statements):
            return [conn.execute(sql, params) for sql, params in statements]
        def close(self): pass
    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', lambda *, batch_limit: Adapter())
    monkeypatch.setattr(config_snapshots, 'api_fields', lambda: [])
    identity = resolve_dispatch_identity()
    assert config_snapshots.capture_remote_start('remote-a', identity) == 'captured'
    rows = conn.execute('SELECT consumer,status,reason FROM ConfigSnapshots ORDER BY consumer').fetchall()
    assert [r['status'] for r in rows] == ['captured','unobservable','unobservable']
    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', lambda *, batch_limit: (_ for _ in ()).throw(RuntimeError('secret-canary')))
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    assert config_snapshots.capture_remote_start('remote-b', identity) == 'snapshot_unavailable'
    assert 'snapshot_unavailable' in caplog.text and 'secret-canary' not in caplog.text


def test_remote_capture_batches_consumers_on_one_connection_and_closes_it(monkeypatch):
    from javdb.integrations.gh_actions.client import resolve_dispatch_identity
    from tests.unit.test_config_snapshots import connection
    from apps.api.services import config_snapshots
    from javdb.infra import config_snapshot_capture

    sqlite = connection()
    opens, batches, closes = [], [], []

    class Adapter:
        def batch_execute(self, statements):
            batches.append(statements)
            return [sqlite.execute(sql, params) for sql, params in statements]

        def close(self):
            closes.append(True)

    def open_connection(*, batch_limit=1):
        opens.append(batch_limit)
        return Adapter()

    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', open_connection)
    monkeypatch.setattr(config_snapshots, 'api_fields', lambda: [])

    assert config_snapshots.capture_remote_start('remote-batched', resolve_dispatch_identity()) == 'captured'
    assert opens == [6]
    assert len(batches) == 1 and len(batches[0]) == 6
    assert closes == [True]
    assert [row['consumer'] for row in sqlite.execute(
        'SELECT consumer FROM ConfigSnapshots WHERE job_id = ? ORDER BY consumer',
        ('remote-batched',),
    )] == ['api_process', 'cli_accessor', 'launched_job']


def test_batched_remote_capture_isolates_one_consumer_readback_failure(monkeypatch):
    from tests.unit.test_config_snapshots import connection, core, STAMP
    from javdb.infra import config_snapshot_capture
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo

    sqlite = connection()
    ConfigSnapshotRepo(sqlite).insert('remote-partial', core().build_snapshot('cli_accessor', [], STAMP))
    closes = []

    class Adapter:
        def batch_execute(self, statements):
            return [sqlite.execute(sql, params) for sql, params in statements]

        def close(self):
            closes.append(True)

    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', lambda *, batch_limit: Adapter())

    evidence = config_snapshot_capture.capture_many('remote-partial', [
        ('api_process', lambda: []),
        ('cli_accessor', None),
        ('launched_job', None),
    ])

    assert [row['status'] for row in evidence] == [
        'captured', 'snapshot_unavailable', 'unobservable',
    ]
    assert evidence[1]['reason'] == 'capture_failed'
    assert closes == [True]


@pytest.mark.parametrize('path,body', [
    ('/api/tasks/daily', {'mode':'pipeline','dry_run':True}),
    ('/api/tasks/daily', {'mode':'spider','dry_run':True}),
    ('/api/tasks/adhoc', {'url':'https://javdb.com/actors/test','dry_run':True}),
    ('/api/jobs/spider', {'dry_run':True}),
])
@pytest.mark.parametrize('status', ['captured','snapshot_unavailable'])
def test_every_local_launch_captures_before_start_with_typed_receipt(path, body, status, monkeypatch, tmp_path):
    from apps.api.routers.tasks import router
    from apps.api.infra.auth import _require_auth
    from apps.api.infra import security
    import socket
    from apps.api.services import task_service, spider_jobs, config_snapshots
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[_require_auth] = lambda: {'sub':'admin','role':'admin'}
    events = []
    dns_calls = []
    def resolve(host, port, *, proto):
        assert host == 'javdb.com' and proto == socket.IPPROTO_TCP
        dns_calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, proto, '', ('93.184.216.34', port or 443))]
    # Exercise the real SSRF guard without consulting external DNS.
    monkeypatch.setattr(security.socket, 'getaddrinfo', resolve)
    monkeypatch.setattr(config_snapshots, 'capture_api_start', lambda job_id: events.append(('capture',job_id)) or {'status':status})
    monkeypatch.setattr(task_service.context, 'RESOLVED_JOB_LOG_DIR', tmp_path)
    def popen(*args, **kwargs):
        assert events[0][0] == 'capture'
        assert kwargs['env']['JAVDB_CONFIG_SNAPSHOT_JOB_ID'] == events[0][1]
        events.append(('launch', events[0][1]))
        return SimpleNamespace(pid=123, poll=lambda: None)
    monkeypatch.setattr(task_service.subprocess, 'Popen', popen)
    class Thread:
        def __init__(self, target, args, **kwargs): self.job_id = args[0]
        def start(self):
            assert events[0] == ('capture',self.job_id)
            events.append(('launch',self.job_id))
    # Keep AnyIO's worker-thread implementation intact when this test runs alone.
    monkeypatch.setattr(spider_jobs, 'threading', SimpleNamespace(Thread=Thread))
    response = TestClient(app).post(path,json=body)
    assert response.status_code == 200, response.text
    assert set(dns_calls) == ({'javdb.com'} if path == '/api/tasks/adhoc' else set())
    receipt = response.json()
    assert events == [('capture',receipt['job_id']),('launch',receipt['job_id'])]
    assert receipt['config_snapshot_status'] == status
    if path == '/api/jobs/spider':
        spider_jobs._spider_jobs.pop(receipt['job_id'])
        spider_jobs._spider_job_semaphore.release()
    else:
        task_service.JOBS.pop(receipt['job_id'])


def test_unreadable_child_store_fails_before_capturing_api_evidence(monkeypatch, tmp_path):
    """A launch refused for its override store leaves no evidence for a job that never ran."""
    from apps.api.services import config_snapshots, context, task_service
    from javdb.infra.config import UnreadableAPIConfigOverrideError
    store = tmp_path / 'api_config_store.json'
    store.write_text('{not json', encoding='utf-8')
    monkeypatch.setattr(context, 'STORE_PATH', store)
    monkeypatch.setattr(task_service.context, 'RESOLVED_JOB_LOG_DIR', tmp_path)
    captured = []
    monkeypatch.setattr(config_snapshots, 'capture_api_start',
                        lambda job_id: captured.append(job_id) or {'status': 'captured'})

    def unexpected_popen(*_args, **_kwargs):
        pytest.fail('launched a child with an unreadable override store')

    monkeypatch.setattr(task_service.subprocess, 'Popen', unexpected_popen)
    with pytest.raises(UnreadableAPIConfigOverrideError):
        task_service._spawn_job('daily', ['python3', '-u', '-m', 'apps.cli.pipeline', '--dry-run'])
    assert captured == []


def test_unreadable_child_store_refuses_spider_job_before_capturing_evidence(monkeypatch, tmp_path):
    """The Spider job route refuses the same store before recording evidence."""
    from apps.api.routers.tasks import router
    from apps.api.infra.auth import _require_auth
    from apps.api.services import config_snapshots, context, spider_jobs
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[_require_auth] = lambda: {'sub': 'admin', 'role': 'admin'}
    store = tmp_path / 'api_config_store.json'
    store.write_text('{not json', encoding='utf-8')
    monkeypatch.setattr(context, 'STORE_PATH', store)
    captured = []
    monkeypatch.setattr(config_snapshots, 'capture_api_start',
                        lambda job_id: captured.append(job_id) or {'status': 'captured'})

    class Thread:
        def __init__(self, *_args, **_kwargs):
            pytest.fail('started a Spider job with an unreadable override store')

    monkeypatch.setattr(spider_jobs, 'threading', SimpleNamespace(Thread=Thread))
    jobs_before = set(spider_jobs._spider_jobs)

    response = TestClient(app).post('/api/jobs/spider', json={'dry_run': True})

    assert response.status_code == 503
    assert captured == []
    assert set(spider_jobs._spider_jobs) == jobs_before


def test_unknown_persisted_reason_never_reaches_admin_api(monkeypatch, caplog):
    from apps.api.routers.config import router
    from apps.api.infra.auth import _require_auth
    from apps.api.services import config_snapshots
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[_require_auth] = lambda: {'sub':'admin','role':'admin'}
    row = dict(consumer='api_process',status='unobservable',reason='secret-canary',snapshot_json=None,digest=None)
    monkeypatch.setattr(config_snapshots, 'read_retained', lambda _: [ConfigSnapshotRepo._decode(row)])
    response = TestClient(app).get('/api/config/job-snapshots/job-a')
    assert response.status_code == 200
    assert response.json()['consumers'][0]['reason'] == 'invalid_evidence'
    assert 'secret-canary' not in response.text + caplog.text


def test_open_shared_breaker_adds_no_wait_to_snapshot_before_launch(monkeypatch, tmp_path, caplog):
    """Removing diagnostic fail-fast must consume the 900s virtual recovery window."""
    from apps.api.services import config_snapshots, task_service
    from javdb.storage import d1_client, d1_port, d1_circuit_breaker
    from tests.unit.test_d1_circuit_breaker import _Clock

    clock = _Clock()
    breaker = d1_circuit_breaker.D1CircuitBreaker(
        enabled=True, trip_threshold=1, probe_interval_sec=5, max_open_sec=900,
        half_open_successes=1, monotonic=clock.monotonic, sleep=clock.sleep,
    )
    url = 'https://api.cloudflare.com/client/v4/accounts/test-account/d1/database/snapshot-open/query'
    monkeypatch.setitem(d1_circuit_breaker._BREAKERS, url, breaker)
    monkeypatch.setattr(d1_client, 'get_d1_account_id', lambda: 'test-account')
    monkeypatch.setattr(d1_client, 'get_d1_database_id', lambda _: 'snapshot-open')
    monkeypatch.setattr(d1_client, 'get_d1_api_token', lambda: 'secret-canary')
    monkeypatch.setattr(config_snapshots, 'api_fields', lambda: [])
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    monkeypatch.setattr(task_service.context, 'RESOLVED_JOB_LOG_DIR', tmp_path)
    posts = []
    def post(_session, request_url, **kwargs):
        posts.append(request_url)
        return SimpleNamespace(status_code=500, text='secret-canary', headers={})
    monkeypatch.setattr(d1_port.requests.Session, 'post', post)
    # A normal client trips the exact shared endpoint before diagnostics start.
    port = d1_port.D1AccessPort(url=url, headers={}, config=d1_port.D1PortConfig(3, 1, 0, 0, 0))
    with pytest.raises(d1_client.D1TransientError):
        port.execute('SELECT 1')
    port.close()
    assert breaker.state == 'open'
    posts.clear()
    launches = []
    monkeypatch.setattr(task_service.subprocess, 'Popen',
                        lambda *a, **kw: launches.append(clock.t) or SimpleNamespace(pid=123, poll=lambda: None))
    result = task_service._spawn_job('daily', ['python3', '-u', '-m', 'apps.cli.pipeline', '--dry-run'])
    try:
        assert launches == [0], 'diagnostic capture waited before launching the job'
        assert clock.t == 0 and posts == []
        assert breaker.state == 'open' and breaker.metrics_snapshot()['probes'] == 0
        assert result['config_snapshot_status'] == 'snapshot_unavailable'
        assert task_service._read_job_meta(result['job_id'])['config_snapshot_status'] == 'snapshot_unavailable'
        events = (tmp_path / 'D1/config_snapshot_events.jsonl').read_text()
        assert 'snapshot_unavailable' in events + caplog.text
        assert 'secret-canary' not in events + caplog.text + json.dumps(result)
    finally:
        task_service.JOBS.pop(result['job_id'], None)


@pytest.mark.parametrize('outcome', ['failure', 'success'])
@pytest.mark.parametrize('initial', ['absent', 'closed', 'open', 'half_open', 'terminal'])
def test_diagnostic_transport_never_changes_shared_breaker(monkeypatch, outcome, initial):
    """Diagnostic POST outcomes must not create, trip, heal, probe or rearm production state."""
    from javdb.infra.config_snapshot_capture import open_snapshot_connection
    from javdb.storage import d1_client, d1_port, d1_circuit_breaker as cb
    from tests.unit.test_d1_circuit_breaker import _Clock
    from tests.unit.test_d1_port_circuit_breaker import _Resp

    url = 'https://api.cloudflare.com/client/v4/accounts/test/d1/database/diagnostic/query'
    monkeypatch.setattr(d1_client, 'get_d1_account_id', lambda: 'test')
    monkeypatch.setattr(d1_client, 'get_d1_database_id', lambda _: 'diagnostic')
    monkeypatch.setattr(d1_client, 'get_d1_api_token', lambda: 'canary-token')
    clock = _Clock()
    breaker = cb.D1CircuitBreaker(
        enabled=True, trip_threshold=3, probe_interval_sec=5, max_open_sec=900,
        half_open_successes=2, monotonic=clock.monotonic, sleep=clock.sleep,
    )
    breaker.record_failure()  # Seed a production failure: diagnostic success must not clear it.
    breaker._state = initial if initial != 'absent' else 'closed'
    breaker._half_open_ok = 1 if initial == 'half_open' else 0
    clock.t = 1000  # A normal TERMINAL acquire could now rearm.
    monkeypatch.setattr(cb, '_BREAKERS', {} if initial == 'absent' else {url: breaker})
    before = {key: value.copy() if isinstance(value, dict) else value
              for key, value in vars(breaker).items()}
    posts = []

    def post(*args, **kwargs):
        posts.append(kwargs['json'])
        return _Resp(500 if outcome == 'failure' else 200)

    monkeypatch.setattr(d1_port.requests.Session, 'post', post)
    conn = open_snapshot_connection()
    try:
        for _ in range(5):  # Cross the ordinary trip threshold.
            if initial in ('open', 'half_open', 'terminal'):
                with pytest.raises(d1_client.D1CircuitOpenError):
                    conn.execute('SELECT 42')
            elif outcome == 'failure':
                with pytest.raises(d1_client.D1TransientError):
                    conn.execute('SELECT 42')
            else:
                assert conn.execute('SELECT 42').fetchone()['ok'] == 1
    finally:
        conn.close()
    assert vars(breaker) == before
    assert clock.t == 1000
    assert len(posts) == (5 if initial in ('absent', 'closed') else 0)
    assert set(cb._BREAKERS) == (set() if initial == 'absent' else {url})


@pytest.mark.parametrize('repo_url,fallback,selected_key,selected_source,expected_repo', [
    ('https://github.com/config-owner/config-repo.git', 'env-owner/env-repo',
     'GIT_REPO_URL', 'config_module', 'config-owner/config-repo'),
    ('invalid-config-url', 'env-owner/env-repo',
     'GH_ACTIONS_REPO', 'environment', 'env-owner/env-repo'),
    (None, 'env-owner/env-repo', 'GH_ACTIONS_REPO', 'environment', 'env-owner/env-repo'),
])
def test_remote_dispatch_snapshot_uses_actual_identity_once(
        monkeypatch, repo_url, fallback, selected_key, selected_source, expected_repo):
    """Real dispatch HTTP and persisted evidence must share the pre-capture resolution."""
    import httpx
    from apps.api.routers import gh_actions
    from apps.api.schemas.gh_actions import DispatchRequest
    from apps.api.services import config_service
    from javdb.infra import config, config_snapshot_capture
    from javdb.integrations.gh_actions.client import GitHubActionsClient
    from tests.unit.test_config_snapshots import connection

    reads = []
    class Module:
        @property
        def GIT_PASSWORD(self):
            reads.append('token')
            return 'config-token-canary'
        @property
        def GIT_REPO_URL(self):
            reads.append('repo')
            if repo_url is None:
                raise AttributeError('absent')
            return repo_url

    monkeypatch.setattr(config, '_config_module', Module())
    monkeypatch.setenv('GH_ACTIONS_REPO', fallback)
    monkeypatch.setattr(config_service, 'load_store', lambda: {
        'GIT_PASSWORD': 'override-token-canary',
        'GIT_REPO_URL': 'https://github.com/override-owner/override-repo.git',
        'GH_ACTIONS_REPO': 'override-owner/override-fallback',
    })
    sqlite = connection()
    requests = []
    class Adapter:
        def batch_execute(self, statements):
            result = [sqlite.execute(sql, params) for sql, params in statements]
            # Configuration changes after capture must not alter the real dispatch.
            monkeypatch.setattr(config, '_config_module', SimpleNamespace(
                GIT_PASSWORD='late-token-canary', GIT_REPO_URL='https://github.com/late/repo.git'))
            monkeypatch.setenv('GH_ACTIONS_REPO', 'late/fallback')
            return result
        def close(self): pass
    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', lambda **_: Adapter())
    def transport(request):
        requests.append(request)
        return httpx.Response(204)
    monkeypatch.setattr(gh_actions, 'GitHubActionsClient', lambda **kw:
                        GitHubActionsClient(**kw, transport=httpx.MockTransport(transport)))
    receipt = gh_actions.dispatch_run(DispatchRequest(workflow_id=123), {'role': 'admin'})
    assert receipt.config_snapshot_status == 'captured'
    assert requests[0].headers['Authorization'] == 'Bearer config-token-canary'
    assert requests[0].url.path == f'/repos/{expected_repo}/actions/workflows/123/dispatches'
    raw = sqlite.execute('SELECT snapshot_json FROM ConfigSnapshots WHERE consumer = ?',
                         ('api_process',)).fetchone()[0]
    fields = {row['key']: row for row in json.loads(raw)['fields']}
    assert fields == {
        'GIT_PASSWORD': {'key': 'GIT_PASSWORD', 'source': 'config_module', 'sensitive': True, 'present': True},
        selected_key: {'key': selected_key, 'source': selected_source, 'sensitive': True, 'present': True},
    }
    assert reads == ['token', 'repo']
    for canary in ('config-token', 'override-token', 'late-token', 'config-owner', 'env-owner',
                   'override-owner', 'late/repo', 'invalid-config-url'):
        assert canary not in raw


def test_dispatch_identity_is_immutable_and_missing_inputs_remain_redacted(monkeypatch):
    from dataclasses import FrozenInstanceError
    from javdb.infra import config, config_snapshot_capture
    from javdb.integrations.gh_actions.client import resolve_dispatch_identity, resolve_token_and_repo
    from apps.api.services.config_snapshots import capture_remote_start
    from tests.unit.test_config_snapshots import connection

    monkeypatch.setattr(config, '_config_module', None)
    monkeypatch.delenv('GH_ACTIONS_REPO', raising=False)
    identity = resolve_dispatch_identity()
    assert resolve_token_and_repo() == ('', '')
    with pytest.raises(FrozenInstanceError):
        identity.token = 'mutation-canary'
    sqlite = connection()
    class Adapter:
        def batch_execute(self, statements):
            return [sqlite.execute(sql, params) for sql, params in statements]
        def close(self): pass
    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', lambda **_: Adapter())
    assert capture_remote_start('missing-inputs', identity) == 'captured'
    raw = sqlite.execute("SELECT snapshot_json FROM ConfigSnapshots WHERE consumer='api_process'").fetchone()[0]
    assert json.loads(raw)['fields'] == [
        {'key': 'GH_ACTIONS_REPO', 'source': 'environment', 'sensitive': True, 'present': False},
        {'key': 'GIT_PASSWORD', 'source': 'default', 'sensitive': True, 'present': False},
    ]


def test_historical_snapshot_read_does_not_block_concurrent_requests(monkeypatch):
    """An async route calling the sync D1 reader stalls the independent ping."""
    import asyncio
    import threading
    import httpx
    from apps.api.routers.config import router
    from apps.api.infra.auth import _require_auth
    from apps.api.services import config_snapshots

    started, release = threading.Event(), threading.Event()
    reader_threads = []
    def read(_job_id):
        reader_threads.append(threading.get_ident())
        started.set()
        release.wait(3)
        return []
    monkeypatch.setattr(config_snapshots, 'read_retained', read)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[_require_auth] = lambda: {'sub': 'admin', 'role': 'admin'}
    @app.get('/ping')
    async def ping():
        return {'read_still_held': not release.is_set()}

    async def exercise():
        loop_thread = threading.get_ident()
        # The watchdog bounds even the defective event-loop-blocking route.
        watchdog = threading.Timer(2, release.set)
        watchdog.start()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            history = asyncio.create_task(client.get('/api/config/job-snapshots/job-a'))
            try:
                assert await asyncio.to_thread(started.wait, 1)
                concurrent = await client.get('/ping')
                assert concurrent.json() == {'read_still_held': True}
                assert reader_threads != [loop_thread]
            finally:
                release.set()
                response = await history
                watchdog.cancel()
                watchdog.join()
            assert response.status_code == 200
            assert all(row['status'] == 'snapshot_unavailable' for row in response.json()['consumers'])
    asyncio.run(exercise())


@pytest.mark.parametrize('path,body', [
    ('/api/tasks/daily', {'mode': 'pipeline', 'dry_run': True}),
    ('/api/tasks/daily', {'mode': 'spider', 'dry_run': True}),
    ('/api/tasks/adhoc', {'url': 'https://javdb.com/actors/test', 'dry_run': True}),
    ('/api/jobs/spider', {'dry_run': True}),
])
@pytest.mark.parametrize('status', ['captured', 'snapshot_unavailable'])
def test_local_launch_capture_does_not_block_concurrent_requests(path, body, status, monkeypatch, tmp_path):
    """Hold real launch services at synchronous capture while an ASGI ping completes."""
    import asyncio
    import socket
    import threading
    import httpx
    from apps.api.routers.tasks import router
    from apps.api.infra.auth import _require_auth
    from apps.api.infra import security
    from apps.api.services import config_snapshots, task_service, spider_jobs

    started, release = threading.Event(), threading.Event()
    events, service_threads = [], []
    def capture(job_id):
        events.append(('capture', job_id))
        service_threads.append(threading.get_ident())
        started.set()
        release.wait(3)
        return {'status': status}
    monkeypatch.setattr(config_snapshots, 'capture_api_start', capture)
    monkeypatch.setattr(task_service.context, 'RESOLVED_JOB_LOG_DIR', tmp_path)
    def resolve(host, port, *, proto):
        assert host == 'javdb.com' and proto == socket.IPPROTO_TCP
        return [(socket.AF_INET, socket.SOCK_STREAM, proto, '', ('93.184.216.34', port or 443))]
    monkeypatch.setattr(security.socket, 'getaddrinfo', resolve)
    def launch(job_id):
        assert release.is_set()
        events.append(('launch', job_id))
        service_threads.append(threading.get_ident())
    def popen(*args, **kwargs):
        launch(kwargs['env']['JAVDB_CONFIG_SNAPSHOT_JOB_ID'])
        return SimpleNamespace(pid=123, poll=lambda: None)
    monkeypatch.setattr(task_service.subprocess, 'Popen', popen)
    class Thread:
        def __init__(self, target, args, **kwargs):
            self.job_id = args[0]
        def start(self):
            launch(self.job_id)
    # Patch the service binding only; AnyIO must use real worker threads.
    monkeypatch.setattr(spider_jobs, 'threading', SimpleNamespace(Thread=Thread))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[_require_auth] = lambda: {'sub': 'admin', 'role': 'admin'}
    @app.get('/ping')
    async def ping():
        return {'capture_still_held': not release.is_set()}

    async def exercise():
        loop_thread = threading.get_ident()
        # Bound the defective path without relying on a latency threshold for GREEN.
        watchdog = threading.Timer(2, release.set)
        watchdog.start()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                request = asyncio.create_task(client.post(path, json=body))
                try:
                    assert await asyncio.to_thread(started.wait, 1)
                    ping = await client.get('/ping')
                    assert ping.json() == {'capture_still_held': True}
                    assert len(events) == 1 and events[0][0] == 'capture'
                finally:
                    release.set()
                    response = await request
                assert response.status_code == 200, response.text
                receipt = response.json()
                assert receipt['config_snapshot_status'] == status
                assert events == [('capture', receipt['job_id']), ('launch', receipt['job_id'])]
                assert len(service_threads) == 2 and loop_thread not in service_threads
        finally:
            release.set()
            watchdog.cancel()
            watchdog.join()
            if events:
                job_id = events[0][1]
                if path == '/api/jobs/spider':
                    if spider_jobs._spider_jobs.pop(job_id, None) is not None:
                        spider_jobs._spider_job_semaphore.release()
                else:
                    task_service.JOBS.pop(job_id, None)
    asyncio.run(exercise())
