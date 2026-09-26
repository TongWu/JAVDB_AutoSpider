"""Admin-facing provenance adapter; never substitute the API resolver for a child."""
from javdb.infra.config_snapshot import (
    CONSUMERS, build_snapshot, empty_consumer, observed_consumer, redact_field,
)
from javdb.infra.config_snapshot_capture import capture, capture_many, open_snapshot_connection
from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo
from javdb.integrations.gh_actions.client import DispatchIdentity


def api_fields():
    from apps.api.services.config_service import load_runtime_config_with_sources
    from apps.api.services.context import CONFIG_META_FIELDS
    values, sources = load_runtime_config_with_sources()
    sensitive = {field['key'] for field in CONFIG_META_FIELDS if field['sensitive']}
    return [redact_field(key, value, sources[key], key in sensitive) for key, value in values.items()]


def capture_api_start(job_id: str) -> dict:
    return capture(job_id, 'api_process', api_fields)


def get_consumers() -> dict:
    from javdb.infra.config import observed_config_fields
    consumers = []
    for consumer, builder in [('api_process', api_fields), ('cli_accessor', observed_config_fields)]:
        try:
            consumers.append(observed_consumer(build_snapshot(consumer, builder())))
        except Exception:
            consumers.append(empty_consumer(consumer, 'snapshot_unavailable', 'observation_failed'))
    consumers.append(empty_consumer('launched_job', 'unobservable', 'not_observed_in_this_process'))
    return {'schema_version': 1, 'consumers': consumers}


def read_retained(job_id: str) -> list:
    conn = open_snapshot_connection()
    try:
        return ConfigSnapshotRepo(conn).read(job_id)
    finally:
        conn.close()


def get_job_snapshots(job_id: str) -> dict:
    try:
        found = {row['consumer']: row for row in read_retained(job_id)}
        reason = 'no_retained_evidence'
    except Exception:
        found = {}
        reason = 'storage_unavailable'
    return {'schema_version': 1, 'job_id': job_id,
            'consumers': [found.get(consumer, empty_consumer(consumer, 'snapshot_unavailable', reason))
                          for consumer in CONSUMERS]}


def capture_remote_start(job_id: str, identity: DispatchIdentity) -> str:
    """Remote consumers are independently unobservable, never inferred from API state."""
    evidence = capture_many(job_id, [
        ('api_process', lambda: [
            redact_field('GIT_PASSWORD', identity.token, identity.token_source),
            redact_field(identity.repo_key, identity.repo, identity.repo_source),
        ]),
        ('cli_accessor', None),
        ('launched_job', None),
    ])
    return 'snapshot_unavailable' if any(row['status'] == 'snapshot_unavailable' for row in evidence) else 'captured'
