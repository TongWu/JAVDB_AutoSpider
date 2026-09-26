"""ADR-061: leaking credentials, replacing evidence or inventing capture is a defect."""
import hashlib
import importlib
import json
from pathlib import Path
import sqlite3

import pytest

STAMP = '2026-09-22T00:00:00.000Z'
EPOCH = 1790035200
ROOT = Path(__file__).resolve().parents[2]


def core():
    return importlib.import_module('javdb.infra.config_snapshot')


@pytest.mark.parametrize('key,value', [
    ('QB_PASSWORD', 'secret-canary'), ('API_SECRET_KEY', 'secret-canary'),
    ('ADMIN_PASSWORD_HASH', 'secret-canary'), ('JAVDB_SESSION_COOKIE', 'secret-canary'),
    ('PROXY_POOL', [{'http': 'https://user:secret-canary@proxy'}]),
    ('PROXY_HTTP', 'https://user:secret-canary@proxy'),
    ('CLOUDFLARE_API_TOKEN', 'secret-canary'), ('UNKNOWN_SETTING', {'token': 'secret-canary'}),
    ('QB_URL', 'https://user:secret-canary@host/?token=secret-canary'),
    ('GIT_PASSWORD', 'secret-canary'), ('RCLONE_CONFIG_BASE64', 'secret-canary'),
    ('JAVDB_USERNAME', 'secret-canary'), ('SECRETS_ENCRYPTION_KEY', 'secret-canary'),
])
def test_sensitive_categories_never_store_values(key, value):
    field = core().redact_field(key, value, 'config_module')
    assert field == {'key': key, 'source': 'config_module', 'sensitive': True, 'present': True}
    assert 'secret-canary' not in json.dumps(field)


def test_reviewed_values_and_source_validation():
    m = core()
    assert m.redact_field('PAGE_END', 7, 'default')['value'] == 7
    assert m.redact_field('DRY_RUN', False, 'launch_options')['value'] is False
    assert 'value' not in m.redact_field('PAGE_END', 'secret-canary', 'default')
    assert 'value' not in m.redact_field('PAGE_END', 7, 'default', sensitive=True)
    assert 'value' not in m.redact_field('PAGE_END', float('nan'), 'default')
    assert 'value' not in m.redact_field('PAGE_END', 2**54, 'default')
    assert m.redact_field('PAGE_END', 7, 'secret-canary')['source'] == 'unknown'


def test_digest_only_redacted_representation_and_copy():
    m = core()
    a = m.build_snapshot('api_process', [m.redact_field('QB_PASSWORD', 'first', 'default'), m.redact_field('PAGE_END', 7, 'default')], STAMP)
    b = m.build_snapshot('api_process', [m.redact_field('PAGE_END', 7, 'default'), m.redact_field('QB_PASSWORD', 'second', 'default')], STAMP)
    assert m.digest_snapshot(a) == m.digest_snapshot(b)
    expected = json.dumps(a, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    assert m.digest_snapshot(a) == hashlib.sha256(expected.encode()).hexdigest()
    fields = [m.redact_field('PAGE_END', 7, 'default')]
    snapshot = m.build_snapshot('cli_accessor', fields, STAMP)
    fields[0]['value'] = 99
    assert snapshot['fields'][0]['value'] == 7


def connection():
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.executescript((ROOT / 'javdb/migrations/d1/2026_09_22_add_config_snapshots.sql').read_text())
    return conn


def test_insert_only_replay_and_update_guard():
    m = core()
    repo_module = importlib.import_module('javdb.storage.repos.config_snapshot_repo')
    conn = connection()
    repo = repo_module.ConfigSnapshotRepo(conn)
    snapshot = m.build_snapshot('api_process', [m.redact_field('PAGE_END', 7, 'default')], STAMP)
    first = repo.insert('job-a', snapshot)
    replay = repo.insert('job-a', snapshot)
    assert first == replay
    assert replay['snapshot']['fields'][0]['value'] == 7
    with pytest.raises(sqlite3.IntegrityError, match='immutable'):
        conn.execute("UPDATE ConfigSnapshots SET digest = 'changed'")


def test_retention_exact_boundary_and_dry_run():
    m = core()
    repo_module = importlib.import_module('javdb.storage.repos.config_snapshot_repo')
    repo = repo_module.ConfigSnapshotRepo(connection())
    repo.insert('job-a', m.build_snapshot('api_process', [], STAMP))
    expiry = EPOCH + 90 * 86400
    assert len(repo.read('job-a', expiry - 1)) == 1
    assert repo.read('job-a', expiry) == []
    assert repo.cleanup(expiry, apply=False) == 1
    assert len(repo.read('job-a', expiry - 1)) == 1
    assert repo.cleanup(expiry, apply=True) == 1
    assert repo.read('job-a', expiry - 1) == []


def test_unknown_and_unavailable_never_carry_digest():
    for status in ('unobservable', 'snapshot_unavailable'):
        result = core().empty_consumer('launched_job', status, 'no_retained_evidence')
        assert result['snapshot'] is None and result['digest'] is None


def test_shared_golden_is_language_neutral():
    fixture = json.loads((ROOT / 'docs/api/contract/config_snapshot_golden.json').read_text())
    m = core()
    snapshot = m.build_snapshot('api_process', [m.redact_field(**item) for item in fixture['inputs']], STAMP)
    assert snapshot == fixture['snapshot']
    assert m.canonical_json(snapshot) == fixture['canonical']
    assert m.digest_snapshot(snapshot) == fixture['digest']


@pytest.mark.parametrize('status,reason', [('captured', 'secret-canary'), ('unobservable', 'secret-canary'), ('unobservable', None), ('captured', 'capture_failed')])
def test_sql_rejects_incompatible_reason(status, reason):
    conn = connection()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute('INSERT INTO ConfigSnapshots VALUES (?,?,?,?,?,?,?,?)',
                     ('bad', 'api_process', STAMP, EPOCH + 99999999, status, reason,
                      '{}' if status == 'captured' else None, 'bad' if status == 'captured' else None))


@pytest.mark.parametrize('column,value', [('reason', 'secret-canary'), ('status', 'secret-canary'), ('snapshot_json', '{"secret":"secret-canary"}'), ('digest', 'secret-canary')])
def test_untrusted_retained_rows_fail_closed(column, value, caplog):
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo
    snapshot = core().build_snapshot('api_process', [], STAMP)
    row = dict(consumer='api_process', status='captured', reason=None,
               snapshot_json=core().canonical_json(snapshot), digest=core().digest_snapshot(snapshot))
    row[column] = value
    result = ConfigSnapshotRepo._decode(row)
    assert result == core().empty_consumer('api_process', 'snapshot_unavailable', 'invalid_evidence')
    assert 'secret-canary' not in json.dumps(result) + caplog.text


def test_unknown_persisted_consumer_is_skipped_without_reclassifying_it():
    """Untrusted consumer labels must not escape or become a known consumer."""
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo

    snapshot = core().build_snapshot('api_process', [], STAMP)
    known = dict(
        consumer='api_process', status='captured', reason=None,
        snapshot_json=core().canonical_json(snapshot), digest=core().digest_snapshot(snapshot),
    )
    unknown = dict(
        consumer='attacker-controlled', status='captured', reason=None,
        snapshot_json='{"secret":"secret-canary"}', digest='secret-canary',
    )

    class Cursor:
        def fetchall(self):
            return [unknown, known]

    class Connection:
        def execute(self, *_args, **_kwargs):
            return Cursor()

    assert ConfigSnapshotRepo(Connection()).read('job-a', EPOCH) == [
        {'consumer': 'api_process', 'status': 'captured', 'reason': None,
         'snapshot': snapshot, 'digest': core().digest_snapshot(snapshot)}
    ]


@pytest.mark.parametrize('status,reason', [('captured', 'capture_failed'), ('unobservable', 'storage_unavailable'), ('snapshot_unavailable', 'not_observed_in_this_process'), ('snapshot_unavailable', 'secret-canary')])
def test_typed_contract_rejects_invalid_state_reason_pairs(status, reason):
    from apps.api.schemas.config_snapshots import ConfigConsumer
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        ConfigConsumer(consumer='api_process',status=status,reason=reason,snapshot=None,digest=None)


def test_openapi_exposes_finite_reasons_environment_and_all_launch_receipts():
    from typing import get_args
    schema = json.loads((ROOT / 'docs/api/openapi.json').read_text())['components']['schemas']
    reasons = schema['ConfigConsumer']['properties']['reason']['anyOf'][0]['enum']
    assert set(reasons) == set(get_args(core().Reason))
    assert 'environment' in schema['ConfigSnapshotField']['properties']['source']['enum']
    for name in ['DispatchResponse','TriggerTaskResponse','SpiderJobSubmitResponse','QbFilterSmallResponse','RcloneRunResponse','CleanupStaleResponse','SessionRollbackResponse','OnboardingTestResponse']:
        assert 'job_id' in schema[name]['properties']
        assert 'config_snapshot_status' in schema[name]['properties']
    assert 'job_id' in schema['DispatchResponse']['required']


def test_matching_digest_does_not_make_an_unredacted_row_trusted():
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo
    snapshot = core().build_snapshot('api_process', [], STAMP)
    snapshot['fields'] = [dict(key='QB_PASSWORD',source='environment',sensitive=False,present=True,value='secret-canary')]
    row = dict(consumer='api_process',status='captured',reason=None,snapshot_json=core().canonical_json(snapshot),digest=core().digest_snapshot(snapshot))
    result = ConfigSnapshotRepo._decode(row)
    assert result['reason'] == 'invalid_evidence'
    assert 'secret-canary' not in json.dumps(result)


@pytest.mark.parametrize('change', ['value', 'source', 'timestamp', 'unobservable'])
def test_nonidentical_replay_fails_closed_and_retains_original(change, caplog):
    from copy import deepcopy
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo
    m = core()
    conn = connection()
    repo = ConfigSnapshotRepo(conn)
    snapshot = m.build_snapshot('api_process', [m.redact_field('PAGE_END', 7, 'default'),
                                               m.redact_field('QB_PASSWORD', 'secret-canary', 'default')], STAMP)
    first = repo.insert('job-a', snapshot)
    before = tuple(conn.execute('SELECT * FROM ConfigSnapshots').fetchone())
    attempted = deepcopy(snapshot)
    field = next(f for f in attempted['fields'] if f['key'] == 'PAGE_END')
    if change == 'value':
        field['value'] = 99
    elif change == 'source':
        field['source'] = 'override_store'
    elif change == 'timestamp':
        attempted['captured_at'] = '2026-09-22T00:00:01.000Z'
    if change == 'unobservable':
        result = repo.insert_unobservable('job-a', 'api_process')
    else:
        result = repo.insert('job-a', attempted)
    assert result == m.empty_consumer('api_process', 'snapshot_unavailable', 'invalid_evidence')
    assert tuple(conn.execute('SELECT * FROM ConfigSnapshots').fetchone()) == before
    assert repo.read('job-a', EPOCH) == [first]
    assert 'secret-canary' not in json.dumps(result) + caplog.text


def test_captured_replay_cannot_claim_an_unobservable_row():
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo
    repo = ConfigSnapshotRepo(connection())
    first = repo.insert_unobservable('job-a', 'api_process')
    assert repo.insert_unobservable('job-a', 'api_process') == first
    result = repo.insert('job-a', core().build_snapshot('api_process', [], STAMP))
    assert result == core().empty_consumer('api_process', 'snapshot_unavailable', 'invalid_evidence')


def test_conflict_capture_alerts_without_returning_retained_payload(monkeypatch, caplog, tmp_path):
    from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo
    from javdb.infra import config_snapshot_capture
    conn = connection()
    repo = ConfigSnapshotRepo(conn)
    first = repo.insert('job-a', core().build_snapshot('api_process', [core().redact_field('PAGE_END', 7, 'default')], STAMP))
    class Adapter:
        execute = conn.execute
        def close(self):
            pass
    monkeypatch.setattr(config_snapshot_capture, 'open_snapshot_connection', Adapter)
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    result = config_snapshot_capture.capture('job-a', 'api_process', lambda: [
        core().redact_field('PAGE_END', 99, 'default'),
        core().redact_field('QB_PASSWORD', 'secret-canary', 'default'),
    ])
    assert result == core().empty_consumer('api_process', 'snapshot_unavailable', 'capture_failed')
    assert repo.read('job-a', EPOCH) == [first]
    events = (tmp_path / 'D1/config_snapshot_events.jsonl').read_text()
    assert 'snapshot_unavailable' in caplog.text
    assert 'secret-canary' not in json.dumps(result) + caplog.text + events
