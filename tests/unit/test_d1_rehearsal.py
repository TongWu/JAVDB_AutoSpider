"""Synthetic-only ADR-062 evidence and mutation-boundary tests."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest

from javdb.storage import d1_rehearsal_evidence as evidence

SQL = {
    'history': '''CREATE TABLE MovieHistory(Id INTEGER PRIMARY KEY, Href TEXT, SessionId TEXT);
CREATE TABLE TorrentHistory(Id INTEGER PRIMARY KEY, MovieHistoryId INTEGER, SubtitleIndicator INTEGER, CensorIndicator INTEGER, SessionId TEXT);
CREATE TABLE PendingMovieHistoryWrites(SessionId TEXT, Href TEXT, ApplyState TEXT);
CREATE TABLE PendingTorrentHistoryWrites(SessionId TEXT, Href TEXT, ApplyState TEXT, SubtitleIndicator INTEGER, CensorIndicator INTEGER);
INSERT INTO MovieHistory VALUES (1, 'same', 's1');
INSERT INTO PendingMovieHistoryWrites VALUES ('s2', 'same', 'pending');''',
    'reports': '''CREATE TABLE ReportSessions(Id TEXT PRIMARY KEY, Status TEXT, WriteMode TEXT);
CREATE TABLE ReportMovies(Id INTEGER PRIMARY KEY, SessionId TEXT REFERENCES ReportSessions(Id));
CREATE TABLE ReportTorrents(Id INTEGER PRIMARY KEY, ReportMovieId INTEGER REFERENCES ReportMovies(Id));
INSERT INTO ReportSessions VALUES ('s1','committed','pending'),('s2','in_progress','pending');
INSERT INTO ReportMovies VALUES (1,'s1');
INSERT INTO ReportTorrents VALUES (1,1);''',
    'operations': 'CREATE TABLE PikpakHistory(SessionId TEXT); CREATE TABLE RcloneInventory(Path TEXT); CREATE TABLE DedupRecords(SessionId TEXT); INSERT INTO DedupRecords VALUES (\'s1\');',
}


def snapshots(sql=None):
    return {name: evidence.inspect_sql(value) for name, value in (sql or SQL).items()}


def test_clean_artifacts_and_legitimate_pending_history_overlap():
    data = snapshots()
    checks = evidence.check_invariants(data)
    assert not [c for c in checks if c['status'] == 'failed']
    assert data['history']['row_counts']['MovieHistory'] == 1
    assert len(data['reports']['ddl_sha256']) == 64


@pytest.mark.parametrize('db,extra,name', [
    ('reports', 'INSERT INTO ReportTorrents VALUES (2,99);', 'reports.ReportTorrents.parent'),
    ('reports', "INSERT INTO ReportMovies VALUES (2,'missing');", 'reports.ReportMovies.session'),
    ('history', "INSERT INTO PendingMovieHistoryWrites VALUES ('s1','x','pending');", 'history.PendingMovieHistoryWrites.terminal'),
    ('history', "INSERT INTO PendingTorrentHistoryWrites VALUES ('s2','x','oops',1,0);", 'history.PendingTorrentHistoryWrites.apply_state'),
    ('reports', "INSERT INTO ReportSessions VALUES ('s3','unknown','pending');", 'reports.ReportSessions.lifecycle'),
    ('operations', "INSERT INTO DedupRecords VALUES ('missing');", 'operations.DedupRecords.session'),
])
def test_damaged_fixtures_fail_with_specific_diagnostics(db, extra, name):
    sql = dict(SQL)
    sql[db] += extra
    checks = evidence.check_invariants(snapshots(sql))
    assert any(c['name'] == name and c['status'] == 'failed' for c in checks)


def test_missing_required_tables_and_null_legacy_session_are_explicit():
    sql = dict(SQL)
    sql['history'] = "CREATE TABLE MovieHistory(SessionId TEXT); INSERT INTO MovieHistory VALUES(NULL);"
    checks = evidence.check_invariants(snapshots(sql))
    assert any(c['status'] == 'failed' and 'required' in c['name'] for c in checks)
    assert any(c['status'] == 'unverifiable' and c.get('count') == 1 for c in checks)


@pytest.mark.parametrize('sql', [
    "ATTACH DATABASE '/tmp/rehearsal-unwanted.db' AS extra;",
    'CREATE VIRTUAL TABLE x USING fts5(body);',
    'CREATE VIEW x AS SELECT 1;',
    'CREATE TABLE x(a); CREATE TRIGGER t AFTER INSERT ON x BEGIN DELETE FROM x; END;',
    "SELECT load_extension('bad');", 'PRAGMA writable_schema=ON;',
    'BEGIN; CREATE TABLE x(a); COMMIT;',
])
def test_unsupported_sql_is_rejected(sql):
    with pytest.raises(ValueError):
        evidence.inspect_sql(sql)

from javdb.storage import d1_rehearsal as rehearsal


def apply_rehearsal(policy, bundle_dir, backend, output):
    """Existing lifecycle mutation cases explicitly opt in to their test account."""
    return rehearsal.rehearse(policy, bundle_dir, backend, output, apply=True,
                              confirm_account=policy['rehearsal_account_id'])


def uid(n):
    return str(UUID(int=n))


def policy():
    return {'version': 1, 'production_inventory_complete': True,
            'production_accounts': ['a' * 32], 'production_database_ids': [uid(1), uid(2), uid(3)],
            'source_account_id': 'a' * 32,
            'sources': dict(zip(evidence.DATABASES, [uid(1), uid(2), uid(3)])),
            'rehearsal_account_id': 'b' * 32}


class FakeD1:
    """Synthetic transport: never connects to D1 or reads application config."""
    def __init__(self, account=None):
        self.account_id = account or 'b' * 32
        self.targets = {}
        self.sql = {}
        self.mutations = []
        self.fail_import = False
        self.wrong_id = None
        self.changed_name = False

    def create(self, name):
        identity = {'uuid': self.wrong_id or uid(100 + len(self.targets)), 'name': name,
                    'created_at': datetime.now(timezone.utc).isoformat()}
        self.targets[identity['uuid']] = identity
        self.mutations.append(('create', identity['uuid']))
        return dict(identity)

    def metadata(self, database_id):
        data = dict(self.targets[database_id])
        if self.changed_name:
            data['name'] = 'unexpected'
        return data

    def import_sql(self, database_id, path):
        self.mutations.append(('import', database_id))
        if self.fail_import:
            raise RuntimeError('sensitive provider message MUST NOT appear')
        self.sql[database_id] = Path(path).read_text()

    def inspect(self, database_id):
        return evidence.inspect_sql(self.sql[database_id])

    def export_sql(self, database_id, path):
        Path(path).write_text(SQL[dict(zip([uid(1), uid(2), uid(3)], evidence.DATABASES))[database_id]])

    def delete(self, database_id):
        self.mutations.append(('delete', database_id))
        del self.targets[database_id]


@pytest.fixture
def bundle(tmp_path):
    folder = tmp_path / 'backup'
    folder.mkdir()
    entries = {}
    for i, (name, sql) in enumerate(SQL.items()):
        (folder / f'{name}.sql').write_text(sql)
        start = datetime(2026, 9, 20, 10, i, tzinfo=timezone.utc)
        entries[name] = {'source_account_id': 'a' * 32, 'source_database_id': uid(i + 1),
                         'capture_started_at': start.isoformat(),
                         'capture_finished_at': (start + timedelta(seconds=10)).isoformat(),
                         'sql_sha256': hashlib.sha256(sql.encode()).hexdigest()}
    (folder / 'bundle.json').write_text(json.dumps({'version': 1, 'status': 'captured', 'databases': entries}))
    return folder


@pytest.mark.parametrize('change', [
    {'rehearsal_account_id': 'a' * 32}, {'production_accounts': []},
    {'production_inventory_complete': False}, {'production_database_ids': []},
    {'rehearsal_account_id': '../account'},
    {'sources': {'history': uid(1)}},
])
def test_reject_ambiguous_policy_before_any_write(change, bundle, tmp_path):
    p = policy()
    p.update(change)
    backend = FakeD1()
    with pytest.raises(ValueError):
        apply_rehearsal(p, bundle, backend, tmp_path / 'run')
    assert backend.mutations == []


@pytest.mark.parametrize('damage', ['hash', 'timestamp', 'source', 'sql'])
def test_bundle_preflight_precedes_all_remote_writes(damage, bundle, tmp_path):
    doc = json.loads((bundle / 'bundle.json').read_text())
    row = doc['databases']['operations']
    if damage == 'hash':
        row['sql_sha256'] = '0' * 64
    elif damage == 'timestamp':
        row['capture_started_at'] = 'unknown'
    elif damage == 'source':
        row['source_database_id'] = uid(88)
    else:
        sql = 'CREATE VIEW x AS SELECT 1;'
        (bundle / 'operations.sql').write_text(sql)
        row['sql_sha256'] = hashlib.sha256(sql.encode()).hexdigest()
    (bundle / 'bundle.json').write_text(json.dumps(doc))
    backend = FakeD1()
    with pytest.raises(ValueError):
        apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert backend.mutations == []


def test_production_id_from_create_is_never_imported_or_deleted(bundle, tmp_path):
    backend = FakeD1()
    backend.wrong_id = uid(1)
    result = apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert result['status'] == 'failed'
    assert not [m for m in backend.mutations if m[0] in ('import', 'delete')]


def test_all_three_live_identities_gate_imports(bundle, tmp_path):
    backend = FakeD1()
    backend.changed_name = True
    result = apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert result['status'] == 'failed'
    assert not [m for m in backend.mutations if m[0] == 'import']


def test_success_manifest_records_skew_no_atomicity_and_no_rows(bundle, tmp_path):
    backend = FakeD1()
    result = apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert result['status'] == 'passed'
    assert result['version'] == 1
    assert result['capture_start_skew_seconds'] == 120
    assert result['capture_window_seconds'] == 130
    assert result['cross_database_atomic'] is False
    assert len(result['databases']) == 3
    assert result['unverifiable']
    for db in result['databases'].values():
        assert db['expected'] == db['observed']
        assert db['restore_finished_at']
    text = (tmp_path / 'run' / 'manifest.json').read_text()
    assert 'projections' not in text and 'same' not in text
    assert (tmp_path / 'run').stat().st_mode & 0o777 == 0o700
    assert (tmp_path / 'run' / 'manifest.json').stat().st_mode & 0o777 == 0o600


def test_failure_retains_targets_redacts_errors_and_cleanup_waits_seven_days(bundle, tmp_path):
    backend = FakeD1()
    backend.fail_import = True
    out = tmp_path / 'run'
    result = apply_rehearsal(policy(), bundle, backend, out)
    assert result['status'] == 'failed'
    assert len(backend.targets) == 3
    assert 'sensitive' not in (out / 'manifest.json').read_text()
    assert not [m for m in backend.mutations if m[0] == 'delete']
    created = datetime.fromisoformat(result['started_at'])
    with pytest.raises(ValueError):
        rehearsal.cleanup(policy(), out / 'manifest.json', backend, apply=True, confirm_account='b' * 32, now=created + timedelta(days=6))
    preview = rehearsal.cleanup(policy(), out / 'manifest.json', backend, now=created + timedelta(days=8))
    assert preview['cleanup_status'] == 'preview'
    assert len(backend.targets) == 3
    done = rehearsal.cleanup(policy(), out / 'manifest.json', backend, apply=True, confirm_account='b' * 32, now=created + timedelta(days=8))
    assert done['cleanup_status'] == 'deleted'
    assert backend.targets == {}


def test_cleanup_identity_drift_blocks_all_deletes(bundle, tmp_path):
    backend = FakeD1()
    out = tmp_path / 'run'
    result = apply_rehearsal(policy(), bundle, backend, out)
    backend.changed_name = True
    with pytest.raises(ValueError):
        rehearsal.cleanup(policy(), out / 'manifest.json', backend, apply=True, confirm_account='b' * 32,
                          now=datetime.fromisoformat(result['started_at']) + timedelta(days=8))
    assert len(backend.targets) == 3


def test_capture_records_separate_d1_artifacts(tmp_path):
    backend = FakeD1('a' * 32)
    backend.targets = {uid(i + 1): {'uuid': uid(i + 1), 'name': name, 'created_at': '2026-01-01T00:00:00Z'}
                       for i, name in enumerate(evidence.DATABASES)}
    result = rehearsal.capture(policy(), backend, tmp_path / 'capture')
    assert result['status'] == 'captured'
    assert set(result['databases']) == set(evidence.DATABASES)
    assert backend.mutations == []
    for row in result['databases'].values():
        assert row['capture_started_at'] <= row['capture_finished_at']
        assert len(row['sql_sha256']) == 64

from javdb.storage.d1_rehearsal_transport import D1Transport


def test_transport_uses_explicit_account_token_and_checks_nested_query_errors(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {'success': True, 'result': [{'success': False, 'error': 'secret'}]}

    transport = D1Transport('b' * 32, 'target-secret', '/bin/echo')
    monkeypatch.setattr(transport.session, 'request', lambda *a, **kw: (calls.append((a, kw)) or Response()))
    with pytest.raises(RuntimeError, match='D1 query failed'):
        transport.query(uid(100), 'SELECT 1')
    args, kwargs = calls[0]
    assert args[1].startswith('https://api.cloudflare.com/client/v4/accounts/' + 'b' * 32)
    assert kwargs['timeout'] == 30 and kwargs['allow_redirects'] is False
    assert transport.session.headers['Authorization'] == 'Bearer target-secret'
    assert transport.session.trust_env is False


def test_wrangler_isolated_config_remote_target_and_no_ambient_credentials(monkeypatch, tmp_path):
    import subprocess
    monkeypatch.setenv('CLOUDFLARE_API_TOKEN', 'production-secret')
    monkeypatch.setenv('NODE_OPTIONS', 'untrusted')
    calls = []

    def run(args, **kwargs):
        config = json.loads(Path(args[args.index('--config') + 1]).read_text())
        calls.append((args, kwargs, config))
        return subprocess.CompletedProcess(args, 0, '', '')

    monkeypatch.setattr(subprocess, 'run', run)
    transport = D1Transport('b' * 32, 'target-secret', '/bin/echo')
    sql_path = tmp_path / 'dump.sql'
    sql_path.write_text(SQL['history'])
    transport.import_sql(uid(100), sql_path)
    args, kwargs, config = calls[0]
    assert args[:4] == ['/bin/echo', 'd1', 'execute', 'DB']
    assert '--remote' in args and '--yes' in args
    assert config['d1_databases'][0]['database_id'] == uid(100)
    assert config['account_id'] == 'b' * 32
    assert kwargs['env']['CLOUDFLARE_API_TOKEN'] == 'target-secret'
    assert 'NODE_OPTIONS' not in kwargs['env']
    assert kwargs['env']['HOME'] == kwargs['cwd']
    assert kwargs['timeout'] == 900
    assert 'production-secret' not in repr(calls)


def test_transport_does_not_retry_or_expose_wrangler_failure(monkeypatch, tmp_path):
    import subprocess
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, 'secret SQL', 'secret token')

    monkeypatch.setattr(subprocess, 'run', run)
    transport = D1Transport('b' * 32, 'target-secret', '/bin/echo')
    with pytest.raises(RuntimeError, match='Wrangler command failed') as exc:
        transport.export_sql(uid(100), tmp_path / 'dump.sql')
    assert 'secret' not in str(exc.value)
    assert len(calls) == 1

from apps.cli.db import rehearsal as cli


def test_cli_help_does_not_load_credentials_or_connect(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(['--help'])
    assert exc.value.code == 0
    assert 'cleanup' in capsys.readouterr().out


def test_cli_capture_requires_explicit_export_acknowledgment(tmp_path, monkeypatch):
    config = tmp_path / 'policy.json'
    config.write_text(json.dumps(policy()))
    monkeypatch.setenv('D1_CAPTURE_TOKEN', 'capture-secret')
    assert cli.main(['capture', '--policy', str(config), '--output', str(tmp_path / 'backup')]) == 2
    assert not (tmp_path / 'backup').exists()


def test_cli_failed_rehearsal_nonzero_uses_target_credential(bundle, tmp_path, monkeypatch, capsys):
    config = tmp_path / 'policy.json'
    config.write_text(json.dumps(policy()))
    monkeypatch.setenv('D1_REHEARSAL_TOKEN', 'rehearsal-secret')
    monkeypatch.setenv('CLOUDFLARE_API_TOKEN', 'ambient-production-secret')
    received = []
    backend = FakeD1()
    backend.fail_import = True
    monkeypatch.setattr(cli, 'D1Transport', lambda a, t, w: (received.append((a, t)) or backend))
    result = cli.main(['rehearse', '--policy', str(config), '--bundle', str(bundle),
                       '--output', str(tmp_path / 'run'), '--apply', '--confirm-account', 'b' * 32])
    assert result == 1
    assert received == [('b' * 32, 'rehearsal-secret')]
    assert 'secret' not in capsys.readouterr().out


def test_cli_rejects_identical_capture_and_target_credentials(bundle, tmp_path, monkeypatch):
    config = tmp_path / 'policy.json'
    config.write_text(json.dumps(policy()))
    monkeypatch.setenv('D1_REHEARSAL_TOKEN', 'same-secret')
    monkeypatch.setenv('D1_CAPTURE_TOKEN', 'same-secret')
    assert cli.main(['rehearse', '--policy', str(config), '--bundle', str(bundle),
                     '--output', str(tmp_path / 'run'), '--apply', '--confirm-account', 'b' * 32]) == 2
    assert not (tmp_path / 'run').exists()


def test_partial_create_failure_keeps_orphan_locator_for_reconciliation(bundle, tmp_path):
    backend = FakeD1()
    real_create = backend.create

    def create(name):
        if len(backend.targets) == 1:
            raise TimeoutError('unknown provider result')
        return real_create(name)

    backend.create = create
    result = apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert result['status'] == 'failed'
    assert result['databases']['reports']['creation_attempted_at']
    assert result['databases']['reports']['requested_name']
    assert 'target' not in result['databases']['reports']
    cleaned = rehearsal.cleanup(policy(), tmp_path / 'run' / 'manifest.json', backend, apply=True, confirm_account='b' * 32,
                                now=datetime.fromisoformat(result['started_at']) + timedelta(days=8))
    assert cleaned['cleanup_status'] == 'unresolved'
    assert cleaned['unresolved_creation_attempts'] == ['reports']


def test_partial_cleanup_persists_deleted_receipts_and_can_resume(bundle, tmp_path):
    backend = FakeD1()
    result = apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    real_delete = backend.delete

    def delete(database_id):
        if database_id == uid(101):
            raise RuntimeError('failure')
        real_delete(database_id)

    backend.delete = delete
    now = datetime.fromisoformat(result['started_at']) + timedelta(days=8)
    path = tmp_path / 'run' / 'manifest.json'
    first = rehearsal.cleanup(policy(), path, backend, apply=True, confirm_account='b' * 32, now=now)
    assert first['cleanup_status'] == 'failed'
    assert first['databases']['history']['deleted_at']
    backend.delete = real_delete
    assert rehearsal.cleanup(policy(), path, backend, apply=True, confirm_account='b' * 32, now=now)['cleanup_status'] == 'deleted'


@pytest.mark.parametrize('damage', ['count', 'schema'])
def test_restored_d1_observation_mismatch_fails(bundle, tmp_path, damage):
    backend = FakeD1()
    real_inspect = backend.inspect

    def inspect(database_id):
        observed = real_inspect(database_id)
        if 'MovieHistory' in observed['row_counts']:
            if damage == 'count':
                observed['row_counts']['MovieHistory'] += 1
            else:
                observed['ddl_sha256'] = '0' * 64
        return observed

    backend.inspect = inspect
    result = apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert result['status'] == 'failed'
    assert {'name': 'history.restore_equivalence', 'status': 'failed'} in result['checks']


def test_literal_internal_prefix_filter_does_not_hide_user_tables():
    observed = evidence.inspect_sql('CREATE TABLE acf_data(SessionId TEXT); INSERT INTO acf_data VALUES(NULL);')
    assert observed['row_counts']['acf_data'] == 1


def test_failed_bundle_is_not_accepted_even_when_rows_look_complete(bundle, tmp_path):
    data = json.loads((bundle / 'bundle.json').read_text())
    data['status'] = 'failed'
    (bundle / 'bundle.json').write_text(json.dumps(data))
    backend = FakeD1()
    with pytest.raises(ValueError):
        apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert backend.mutations == []


def test_applied_pending_row_requires_matching_committed_history():
    sql = dict(SQL)
    sql['history'] += "INSERT INTO PendingMovieHistoryWrites VALUES ('s2','missing','applied');"
    assert any(c['name'] == 'history.PendingMovieHistoryWrites.applied_history' and c['status'] == 'failed'
               for c in evidence.check_invariants(snapshots(sql)))


def test_applied_torrent_requires_matching_history_type():
    sql = dict(SQL)
    sql['history'] += "INSERT INTO TorrentHistory VALUES (1,1,1,0,'s2');"
    sql['history'] += "INSERT INTO PendingTorrentHistoryWrites VALUES ('s2','same','applied',0,0);"
    assert any(c['name'] == 'history.PendingTorrentHistoryWrites.applied_history' and c['status'] == 'failed'
               for c in evidence.check_invariants(snapshots(sql)))
    sql['history'] = sql['history'].replace("'applied',0,0", "'applied',1,0")
    assert not any(c['status'] == 'failed' for c in evidence.check_invariants(snapshots(sql)))


def test_extra_bundle_metadata_is_not_copied_into_manifest(bundle, tmp_path):
    doc = json.loads((bundle / 'bundle.json').read_text())
    doc['databases']['history']['token'] = 'should-never-copy-this'
    (bundle / 'bundle.json').write_text(json.dumps(doc))
    apply_rehearsal(policy(), bundle, FakeD1(), tmp_path / 'run')
    assert 'should-never-copy-this' not in (tmp_path / 'run' / 'manifest.json').read_text()


def test_empty_real_schema_definitions_are_supported_synthetic_fixtures():
    from javdb.storage.db import _db_migrations as schema
    data = {name: evidence.inspect_sql(getattr(schema, '_' + name.upper() + '_DDL'))
            for name in evidence.DATABASES}
    assert not any(c['status'] == 'failed' for c in evidence.check_invariants(data))


def test_all_target_preflight_detects_first_target_drift_after_provision(bundle, tmp_path):
    backend = FakeD1()
    real_metadata = backend.metadata

    def metadata(database_id):
        result = real_metadata(database_id)
        if len(backend.targets) == 3 and database_id == uid(100):
            result['created_at'] = '2020-01-01T00:00:00Z'
        return result

    backend.metadata = metadata
    result = apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert result['status'] == 'failed'
    assert len(backend.targets) == 3
    assert not any(m[0] == 'import' for m in backend.mutations)


def test_projection_and_sql_budgets_fail_closed(monkeypatch):
    monkeypatch.setattr(evidence, 'MAX_SQL_BYTES', 10)
    with pytest.raises(ValueError, match='SQL size'):
        evidence.inspect_sql(SQL['reports'])
    monkeypatch.setattr(evidence, 'MAX_SQL_BYTES', 100_000)
    monkeypatch.setattr(evidence, 'MAX_ROWS', 1)
    with pytest.raises(ValueError, match='projection budget'):
        evidence.inspect_sql(SQL['reports'])


def test_import_failure_still_records_specific_backup_integrity_diagnostics(bundle, tmp_path):
    path = bundle / 'reports.sql'
    path.write_text(path.read_text() + "INSERT INTO ReportMovies VALUES (2,'missing');")
    doc = json.loads((bundle / 'bundle.json').read_text())
    doc['databases']['reports']['sql_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    (bundle / 'bundle.json').write_text(json.dumps(doc))
    backend = FakeD1()
    backend.fail_import = True
    result = apply_rehearsal(policy(), bundle, backend, tmp_path / 'run')
    assert result['status'] == 'failed'
    assert any(c['name'] == 'reports.ReportMovies.session' and c['status'] == 'failed'
               for c in result['backup_checks'])
    assert result['stage'] == 'import:history'


def test_authorized_export_is_noninteractive(monkeypatch, tmp_path):
    import subprocess
    calls = []
    monkeypatch.setattr(subprocess, 'run', lambda args, **kwargs:
                        (calls.append(args) or subprocess.CompletedProcess(args, 0, '', '')))
    D1Transport('a' * 32, 'capture-secret', '/bin/echo').export_sql(uid(1), tmp_path / 'out.sql')
    assert '--skip-confirmation' in calls[0]


def test_empty_artifact_cannot_be_a_completed_capture(tmp_path):
    backend = FakeD1('a' * 32)
    backend.targets[uid(1)] = {'uuid': uid(1)}
    backend.export_sql = lambda database_id, path: Path(path).write_text('')
    result = rehearsal.capture(policy(), backend, tmp_path / 'capture')
    assert result['status'] == 'failed'
    assert 'sql_sha256' not in result['databases']['history']


@pytest.fixture
def cli_mutation_boundary(tmp_path, bundle, monkeypatch):
    """A pre-existing synthetic receipt; setup performs no backend mutation."""
    config = tmp_path / 'policy.json'
    config.write_text(json.dumps(policy()))
    backend = FakeD1()
    run_id = 'c' * 32
    started = datetime.now(timezone.utc) - timedelta(days=8)
    rows = {}
    for i, name in enumerate(evidence.DATABASES):
        identity = {'uuid': uid(100 + i), 'name': f'javdb-rehearsal-{run_id}-{name}',
                    'created_at': started.isoformat()}
        backend.targets[identity['uuid']] = identity
        rows[name] = {'target': dict(identity, account_id=backend.account_id)}
    manifest = tmp_path / 'manifest.json'
    rehearsal.write_json(manifest, {'version': 1, 'run_id': run_id, 'databases': rows,
                                   'started_at': started.isoformat(),
                                   'cleanup_after': (started + timedelta(days=7)).isoformat()})
    constructed = []
    monkeypatch.delenv('D1_CAPTURE_TOKEN', raising=False)
    monkeypatch.setenv('D1_REHEARSAL_TOKEN', 'isolated-test-token')
    monkeypatch.setattr(cli, 'D1Transport', lambda *args: (constructed.append(args) or backend))
    arguments = {
        'rehearse': ['rehearse', '--policy', str(config), '--bundle', str(bundle),
                    '--output', str(tmp_path / 'preview-must-not-create')],
        'cleanup': ['cleanup', '--policy', str(config), '--manifest', str(manifest)],
    }
    # Rehearsal provisioning creates new targets; cleanup alone needs the receipts above.
    return arguments, backend, constructed, manifest


@pytest.mark.parametrize('command', ['rehearse', 'cleanup'])
@pytest.mark.parametrize('flags,exit_code', [
    ([], 0),
    (['--confirm-account', 'b' * 32], 0),
    (['--apply'], 2),
    (['--apply', '--confirm-account', 'a' * 32], 2),
    (['--apply', '--confirm-account', 'b' * 32 + ' '], 2),
    (['--apply', '--confirm-account', 'B' * 32], 2),
])
def test_cli_mutation_gate_blocks_transport(command, flags, exit_code, cli_mutation_boundary, tmp_path):
    arguments, backend, constructed, manifest = cli_mutation_boundary
    before = manifest.read_bytes()
    assert cli.main(arguments[command] + flags) == exit_code
    assert constructed == []
    assert backend.mutations == []
    assert manifest.read_bytes() == before
    assert not (tmp_path / 'preview-must-not-create').exists()


@pytest.mark.parametrize('command', ['rehearse', 'cleanup'])
def test_cli_confirmed_apply_reaches_mutation(command, cli_mutation_boundary):
    arguments, backend, constructed, manifest = cli_mutation_boundary
    if command == 'rehearse':
        backend.targets.clear()
    assert cli.main(arguments[command] + ['--apply', '--confirm-account', 'b' * 32]) == 0
    assert len(constructed) == 1
    expected = ['create'] * 3 + ['import'] * 3 if command == 'rehearse' else ['delete'] * 3
    assert [m[0] for m in backend.mutations] == expected


@pytest.mark.parametrize('command', ['rehearse', 'cleanup'])
def test_cli_preview_requires_no_credentials(command, cli_mutation_boundary, monkeypatch, capsys):
    arguments, backend, constructed, manifest = cli_mutation_boundary
    monkeypatch.delenv('D1_REHEARSAL_TOKEN')
    assert cli.main(arguments[command]) == 0
    assert constructed == [] and backend.mutations == []
    assert 'preview' in capsys.readouterr().out


def test_lifecycle_rehearsal_defaults_to_local_preview(bundle, tmp_path):
    backend = FakeD1()
    result = rehearsal.rehearse(policy(), bundle, backend, tmp_path / 'run')
    assert result['status'] == 'preview'
    assert backend.mutations == []
    assert not (tmp_path / 'run').exists()


@pytest.mark.parametrize('confirmation', [None, 'a' * 32, 'b' * 32 + ' ', 'B' * 32])
def test_lifecycle_rehearsal_rejects_unconfirmed_apply(confirmation, bundle, tmp_path):
    backend = FakeD1()
    with pytest.raises(ValueError):
        rehearsal.rehearse(policy(), bundle, backend, tmp_path / 'run',
                           apply=True, confirm_account=confirmation)
    assert backend.mutations == []
    assert not (tmp_path / 'run').exists()


@pytest.mark.parametrize('confirmation', [None, 'a' * 32])
def test_lifecycle_cleanup_rejects_unconfirmed_apply(confirmation, cli_mutation_boundary):
    arguments, backend, constructed, manifest = cli_mutation_boundary
    before = manifest.read_bytes()
    with pytest.raises(ValueError):
        rehearsal.cleanup(policy(), manifest, backend, apply=True, confirm_account=confirmation)
    assert backend.mutations == [] and manifest.read_bytes() == before
