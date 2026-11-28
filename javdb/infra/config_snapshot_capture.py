"""Best-effort job-start diagnostics. Operations D1 is the only evidence store."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import uuid

from javdb.infra.config_snapshot import build_snapshot, empty_consumer, redact_field
from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo

logger = logging.getLogger(__name__)
JOB_ID_PATTERN = r'^[a-zA-Z0-9_-]{1,64}$'


def open_snapshot_connection(*, batch_limit: int = 1):
    # Bounded diagnostics: no retry queue or local-authority fallback.
    from javdb.storage.d1_client import get_d1_account_id, get_d1_api_token, get_d1_database_id
    from javdb.storage.d1_port import D1AccessPort, D1PortConfig

    class Connection:
        def __init__(self):
            account = get_d1_account_id()
            database = get_d1_database_id('operations')
            self.port = D1AccessPort(
                url=f'https://api.cloudflare.com/client/v4/accounts/{account}/d1/database/{database}/query',
                headers={'Authorization': f'Bearer {get_d1_api_token()}', 'Content-Type': 'application/json'},
                config=D1PortConfig(timeout=3, batch_limit=batch_limit, max_retries=0, retry_base_sec=0,
                                    retry_max_sleep_sec=0, breaker_observe_only=True),
            )

        def execute(self, sql, params=()):
            cursors = self.port.execute(sql, params)
            if not cursors or getattr(cursors[0], 'queued', False):
                raise RuntimeError('Snapshot write not acknowledged')
            return cursors[0]

        def batch_execute(self, statements):
            cursors = self.port.batch_execute(statements)
            if len(cursors) != len(statements) or any(getattr(cursor, 'queued', False) for cursor in cursors):
                raise RuntimeError('Snapshot batch not acknowledged')
            return cursors

        def close(self):
            self.port.close()

    return Connection()


def alert_unavailable(job_id: str = '', consumer: str = '') -> None:
    """Constant alert text; never serialize exception strings or config objects."""
    logger.error('config_snapshot snapshot_unavailable')
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print('::error::config_snapshot snapshot_unavailable', flush=True)
    # Sanitized, non-authoritative diagnostic events survive API process restart.
    from javdb.infra.config import db_writes_forbidden
    if not db_writes_forbidden():
        path = Path(os.environ.get('REPORTS_DIR', 'reports')) / 'D1/config_snapshot_events.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as fp:
            fp.write(json.dumps({'event': 'config_snapshot', 'status': 'snapshot_unavailable',
                                 'job_id': job_id if re.fullmatch(JOB_ID_PATTERN, job_id) else None,
                                 'consumer': consumer if consumer in ('api_process', 'cli_accessor', 'launched_job') else None}) + '\n')


def capture(job_id: str, consumer: str, fields_builder=None) -> dict:
    conn = None
    reason = 'capture_failed'
    try:
        from javdb.infra.config import db_writes_forbidden
        if db_writes_forbidden():
            logger.info('config_snapshot skipped: writes forbidden')
            return empty_consumer(consumer, 'snapshot_unavailable', 'writes_forbidden')
        if not re.fullmatch(JOB_ID_PATTERN, job_id):
            raise ValueError('Invalid job ID')
        snapshot = build_snapshot(consumer, fields_builder()) if fields_builder else None
        conn = open_snapshot_connection()
        repo = ConfigSnapshotRepo(conn)
        result = repo.insert(job_id, snapshot) if snapshot else repo.insert_unobservable(job_id, consumer)
        if result['status'] == 'snapshot_unavailable':
            raise RuntimeError('Invalid retained evidence')
        return result
    except Exception:
        try:
            alert_unavailable(job_id, consumer)
        except Exception:
            pass
        return empty_consumer(consumer, 'snapshot_unavailable', reason)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def capture_many(job_id: str, consumers: list[tuple[str, object]]) -> list[dict]:
    """Capture independent consumer evidence through one bounded D1 batch."""
    from javdb.infra.config import db_writes_forbidden

    if db_writes_forbidden():
        logger.info('config_snapshot skipped: writes forbidden')
        return [empty_consumer(consumer, 'snapshot_unavailable', 'writes_forbidden')
                for consumer, _builder in consumers]

    prepared = {}
    results = {}
    for consumer, fields_builder in consumers:
        try:
            if not re.fullmatch(JOB_ID_PATTERN, job_id):
                raise ValueError('Invalid job ID')
            prepared[consumer] = (build_snapshot(consumer, fields_builder())
                                  if fields_builder else None)
        except Exception:
            try:
                alert_unavailable(job_id, consumer)
            except Exception:
                pass
            results[consumer] = empty_consumer(consumer, 'snapshot_unavailable', 'capture_failed')

    conn = None
    if prepared:
        try:
            conn = open_snapshot_connection(batch_limit=len(prepared) * 2)
            retained = ConfigSnapshotRepo(conn).insert_many(job_id, prepared)
            for consumer in prepared:
                result = retained[consumer]
                if result['status'] == 'snapshot_unavailable':
                    try:
                        alert_unavailable(job_id, consumer)
                    except Exception:
                        pass
                    results[consumer] = empty_consumer(consumer, 'snapshot_unavailable', 'capture_failed')
                else:
                    results[consumer] = result
        except Exception:
            for consumer in prepared:
                try:
                    alert_unavailable(job_id, consumer)
                except Exception:
                    pass
                results[consumer] = empty_consumer(consumer, 'snapshot_unavailable', 'capture_failed')
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return [results[consumer] for consumer, _builder in consumers]


def capture_cli_start(options: dict) -> dict:
    """Call after startup imports and argument resolution; never infer API values."""
    job_id = os.environ.pop('JAVDB_CONFIG_SNAPSHOT_JOB_ID', '')
    standalone = not re.fullmatch(JOB_ID_PATTERN, job_id)
    if standalone:
        job_id = 'cli-' + uuid.uuid4().hex
    from javdb.infra.config import observed_config_fields
    requested = [
        ('cli_accessor', observed_config_fields),
        ('launched_job', lambda: [redact_field(key.upper(), value, 'launch_options')
                                  for key, value in options.items() if key != 'cancel_event']),
    ]
    if standalone:
        # No API process exists for this ID; an API parent owns its own row.
        requested.insert(0, ('api_process', None))
    consumers = capture_many(job_id, requested)
    logger.info('CONFIG_SNAPSHOT_JOB_ID=%s', job_id)
    return {'schema_version': 1, 'job_id': job_id, 'consumers': consumers}
