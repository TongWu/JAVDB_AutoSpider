"""Explicit-account, disposable-only backup rehearsal lifecycle (ADR-062)."""
import json
import os
from pathlib import Path
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from javdb.storage.d1_rehearsal_evidence import (
    DATABASES, MAX_SQL_BYTES, check_invariants, digest, inspect_sql, public_snapshot,
)


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def parse_time(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise ValueError('Timezone required')
        return result
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError('Invalid timestamp') from exc


def identifier(value, account=False):
    if not isinstance(value, str):
        raise ValueError('Invalid identity')
    if account:
        if not re.fullmatch('[0-9a-f]{32}', value):
            raise ValueError('Invalid account identity')
    elif str(UUID(value)) != value:
        raise ValueError('Non-canonical database identity')
    return value


def validate_policy(policy):
    if policy.get('version') != 1 or policy.get('production_inventory_complete') is not True:
        raise ValueError('Complete production inventory required')
    for key in ('production_accounts', 'production_database_ids'):
        if not isinstance(policy.get(key), list) or not policy[key]:
            raise ValueError('Production inventory cannot be empty')
        for value in policy[key]:
            identifier(value, account=key == 'production_accounts')
    source = identifier(policy.get('source_account_id'), account=True)
    target = identifier(policy.get('rehearsal_account_id'), account=True)
    if target in [source, *policy['production_accounts']]:
        raise ValueError('Dedicated non-production account required')
    if not isinstance(policy.get('sources'), dict) or set(policy['sources']) != set(DATABASES):
        raise ValueError('Exactly three source databases required')
    for value in policy['sources'].values():
        identifier(value)
    if len(set(policy['sources'].values())) != 3:
        raise ValueError('Source database identities must be distinct')


def require_confirmed_apply(policy, apply, confirm_account):
    """Require explicit consent; never normalize or infer the account value."""
    if apply is not True or confirm_account != policy['rehearsal_account_id']:
        raise ValueError('Mutation requires apply and exact rehearsal account confirmation')


def private_directory(path):
    path = Path(path).resolve()
    # Artifacts must not be placed in any worktree (including linked worktrees).
    if any((parent / '.git').exists() for parent in (path, *path.parents)):
        raise ValueError('Sensitive artifacts must be outside Git')
    path.mkdir(mode=0o700, parents=False, exist_ok=False)
    return path


def write_json(path, value):
    path = Path(path)
    tmp = path.with_name('.' + path.name + '-' + uuid4().hex)
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_json(path):
    return json.loads(Path(path).read_text())


def read_sql(path):
    with Path(path).open('rb') as stream:
        data = stream.read(MAX_SQL_BYTES + 1)
    if len(data) > MAX_SQL_BYTES:
        raise ValueError('SQL size budget exceeded')
    return data.decode('utf-8')


def validate_bundle(policy, folder):
    bundle = read_json(Path(folder) / 'bundle.json')
    if (bundle.get('version') != 1 or bundle.get('status') != 'captured' or
            set(bundle.get('databases', {})) != set(DATABASES)):
        raise ValueError('Unsupported backup bundle')
    sqls, snapshots = {}, {}
    for name, row in bundle['databases'].items():
        if (row.get('source_account_id') != policy['source_account_id'] or
                row.get('source_database_id') != policy['sources'][name]):
            raise ValueError('Backup source identity mismatch')
        start, end = parse_time(row.get('capture_started_at')), parse_time(row.get('capture_finished_at'))
        if end < start or end > datetime.now(timezone.utc):
            raise ValueError('Invalid capture interval')
        sql = read_sql(Path(folder) / f'{name}.sql')
        if digest(sql.encode()) != row.get('sql_sha256'):
            raise ValueError('Backup hash mismatch')
        sqls[name], snapshots[name] = sql, inspect_sql(sql)
    return bundle, sqls, snapshots


def gate_target(policy, backend, receipt, run_id, name):
    """Positive create receipt + fresh provider identity, never a name-only check."""
    validate_policy(policy)
    if backend.account_id != policy['rehearsal_account_id'] or receipt.get('account_id') != backend.account_id:
        raise ValueError('Target account mismatch')
    database_id = identifier(receipt.get('uuid'))
    if database_id in set(policy['production_database_ids']) | set(policy['sources'].values()):
        raise ValueError('Production/source database denied')
    expected_name = f'javdb-rehearsal-{run_id}-{name}'
    if not re.fullmatch('[0-9a-f]{32}', run_id) or receipt.get('name') != expected_name:
        raise ValueError('Missing run ownership proof')
    parse_time(receipt.get('created_at'))
    remote = backend.metadata(database_id)
    if any(remote.get(key) != receipt.get(key) for key in ('uuid', 'name', 'created_at')):
        raise ValueError('Remote ownership identity drift')


def capture(policy, backend, output):
    validate_policy(policy)
    if backend.account_id != policy['source_account_id']:
        raise ValueError('Capture account mismatch')
    output = private_directory(output)
    manifest = {'version': 1, 'status': 'capturing', 'started_at': timestamp(),
                'databases': {}, 'cross_database_atomic': False}
    write_json(output / 'bundle.json', manifest)
    try:
        for name in DATABASES:
            source = policy['sources'][name]
            if backend.metadata(source).get('uuid') != source:
                raise ValueError('Source metadata mismatch')
            row = {'source_account_id': backend.account_id, 'source_database_id': source,
                   'capture_started_at': timestamp()}
            manifest['databases'][name] = row
            write_json(output / 'bundle.json', manifest)
            target = output / f'{name}.sql'
            # Reserve a private file before Wrangler opens it.
            target.touch(mode=0o600, exist_ok=False)
            backend.export_sql(source, target)
            target.chmod(0o600)
            row['capture_finished_at'] = timestamp()
            sql = read_sql(target)
            inspect_sql(sql)
            row['sql_sha256'] = digest(sql.encode())
            write_json(output / 'bundle.json', manifest)
        manifest['status'] = 'captured'
    except Exception as exc:
        manifest.update(status='failed', error_type=type(exc).__name__)
    manifest['finished_at'] = timestamp()
    manifest['cleanup_after'] = (parse_time(manifest['finished_at']) + timedelta(days=7)).isoformat()
    write_json(output / 'bundle.json', manifest)
    return manifest


def rehearse(policy, bundle_dir, backend, output, *, apply=False, confirm_account=None):
    validate_policy(policy)
    if not apply:
        _, _, expected = validate_bundle(policy, bundle_dir)
        return {
            'version': 1, 'status': 'preview',
            'rehearsal_account_id': policy['rehearsal_account_id'],
            'databases': {name: {'expected': public_snapshot(expected[name])} for name in DATABASES},
            'backup_checks': check_invariants(expected),
            'unverifiable': ['remote_target_identity', 'remote_restore'],
        }
    require_confirmed_apply(policy, apply, confirm_account)
    if backend.account_id != policy['rehearsal_account_id']:
        raise ValueError('Rehearsal account mismatch')
    bundle, sqls, expected = validate_bundle(policy, bundle_dir)
    output = private_directory(output)
    started = timestamp()
    run_id = uuid4().hex
    starts = [parse_time(row['capture_started_at']) for row in bundle['databases'].values()]
    ends = [parse_time(row['capture_finished_at']) for row in bundle['databases'].values()]
    result = {
        'version': 1, 'run_id': run_id, 'started_at': started, 'status': 'running',
        'retention_days': 7, 'cleanup_after': (parse_time(started) + timedelta(days=7)).isoformat(),
        'cross_database_atomic': False,
        'capture_start_skew_seconds': (max(starts) - min(starts)).total_seconds(),
        'capture_window_seconds': (max(ends) - min(starts)).total_seconds(),
        'unverifiable': ['cross_database_atomicity', 'provider_credential_scope',
                         'full_row_value_equivalence', 'pre_capture_source_provenance'],
        'databases': {}, 'checks': [], 'backup_checks': check_invariants(expected),
    }
    path = output / 'manifest.json'
    for name in DATABASES:
        # Copy the exact bytes checked above; later input changes cannot redirect import.
        sql_path = output / f'{name}.sql'
        with os.fdopen(os.open(sql_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            stream.write(sqls[name])
        result['databases'][name] = {
            **{key: bundle['databases'][name][key] for key in (
                'source_account_id', 'source_database_id', 'capture_started_at',
                'capture_finished_at', 'sql_sha256')},
            'expected': public_snapshot(expected[name]),
            'requested_name': f'javdb-rehearsal-{run_id}-{name}',
        }
    write_json(path, result)
    observed = {}
    try:
        result['stage'] = 'provision'
        for name in DATABASES:
            row = result['databases'][name]
            row['creation_attempted_at'] = timestamp()
            write_json(path, result)
            created = backend.create(row['requested_name'])
            # Persist even a malformed provider receipt, for diagnosis without deletion.
            row['target'] = {k: created.get(k) for k in ('uuid', 'name', 'created_at')}
            row['target']['account_id'] = backend.account_id
            write_json(path, result)
            if not (parse_time(started) - timedelta(minutes=5) <= parse_time(created.get('created_at'))
                    <= datetime.now(timezone.utc) + timedelta(minutes=5)):
                raise ValueError('Creation receipt is not fresh')
            gate_target(policy, backend, row['target'], run_id, name)
        targets = [r['target']['uuid'] for r in result['databases'].values()]
        if len(set(targets)) != 3:
            raise ValueError('Target IDs are not distinct')
        result['stage'] = 'preflight'
        for name, row in result['databases'].items():
            gate_target(policy, backend, row['target'], run_id, name)
        for name, row in result['databases'].items():
            result['stage'] = f'import:{name}'
            row['restore_started_at'] = timestamp()
            write_json(path, result)
            gate_target(policy, backend, row['target'], run_id, name)
            backend.import_sql(row['target']['uuid'], output / f'{name}.sql')
            row['restore_finished_at'] = timestamp()
            result['stage'] = f'verify:{name}'
            write_json(path, result)
            observed[name] = backend.inspect(row['target']['uuid'])
            row['observed'] = public_snapshot(observed[name])
            result['checks'].append({'name': name + '.restore_equivalence',
                                     'status': 'passed' if row['expected'] == row['observed'] else 'failed'})
            write_json(path, result)
        result['checks'].extend(check_invariants(observed))
        result['status'] = 'failed' if any(c['status'] == 'failed' for c in result['checks'] + result['backup_checks']) else 'passed'
        result['stage'] = 'verified'
    except Exception as exc:
        result.update(status='failed', error_type=type(exc).__name__)
    result['finished_at'] = timestamp()
    result['cleanup_after'] = (parse_time(result['finished_at']) + timedelta(days=7)).isoformat()
    write_json(path, result)
    return result


def cleanup(policy, manifest_path, backend, apply=False, now=None, *, confirm_account=None):
    validate_policy(policy)
    if apply:
        require_confirmed_apply(policy, apply, confirm_account)
    manifest_path = Path(manifest_path)
    if manifest_path.is_symlink() or manifest_path.stat().st_mode & 0o077:
        raise ValueError('Cleanup requires a protected owner receipt')
    result = read_json(manifest_path)
    if result.get('version') != 1 or set(result.get('databases', {})) != set(DATABASES):
        raise ValueError('Invalid cleanup manifest')
    now = now or datetime.now(timezone.utc)
    # Do not trust a shortened due date in the input receipt.
    due = max(parse_time(result['cleanup_after']), parse_time(result['started_at']) + timedelta(days=7))
    if apply and now < due:
        raise ValueError('Retention period has not elapsed')
    pending = []
    unresolved = []
    for name, row in result['databases'].items():
        if row.get('deleted_at'):
            continue
        if 'target' not in row:
            if row.get('creation_attempted_at'):
                unresolved.append(name)
            continue
        if apply:
            gate_target(policy, backend, row['target'], result['run_id'], name)
        pending.append((name, row))
    result['cleanup_status'] = 'preview'
    result['unresolved_creation_attempts'] = unresolved
    if apply:
        for name, row in pending:
            try:
                gate_target(policy, backend, row['target'], result['run_id'], name)
                backend.delete(row['target']['uuid'])
                row['deleted_at'] = timestamp()
                write_json(manifest_path, result)
            except Exception as exc:
                result.update(cleanup_status='failed', cleanup_error_type=type(exc).__name__)
                write_json(manifest_path, result)
                return result
        result['cleanup_status'] = 'unresolved' if unresolved else 'deleted'
        write_json(manifest_path, result)
    return result
