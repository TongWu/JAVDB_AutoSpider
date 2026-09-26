"""ADR-061 pure redaction. Never reuse the editable-config masking policy here."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Literal

Reason = Literal[
    "not_observed_in_this_process", "capture_failed", "writes_forbidden",
    "observation_failed", "no_retained_evidence", "storage_unavailable", "invalid_evidence",
]

CONSUMERS = ('api_process', 'cli_accessor', 'launched_job')
SOURCES = {'default', 'config_module', 'override_store', 'derived', 'launch_options', 'environment', 'unknown'}
# Explicit allowlist: a newly added config field is metadata-only until reviewed.
SAFE_INTEGERS = frozenset('''PAGE_START PAGE_END START_PAGE END_PAGE PAGE_SCAN_MAX
PAGE_SCAN_STOP_AFTER REQUEST_TIMEOUT LOGIN_ATTEMPTS_PER_PROXY_LIMIT
LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH MAX_MOVIES_PHASE1 MAX_MOVIES_PHASE2
PHASE2_MIN_COMMENTS MIN_FILE_SIZE_MB DELAY_BETWEEN_ADDITIONS
ALWAYS_BYPASS_TIME'''.split())
SAFE_BOOLEANS = frozenset('''DRY_RUN PAGE_SCAN_DYNAMIC AUTO_START SKIP_CHECKING
QB_VERIFY_TLS QB_ALLOW_INSECURE_HTTP IGNORE_HISTORY USE_HISTORY IGNORE_RELEASE_DATE
USE_PROXY NO_PROXY NO_RCLONE_FILTER DISABLE_ALL_FILTERS ENABLE_DEDUP ENABLE_REDOWNLOAD
PARSE_ALL ALL FROM_PIPELINE SEQUENTIAL PIKPAK_INDIVIDUAL'''.split())
SAFE_ENUMS = {
    'STORAGE_BACKEND': {'sqlite', 'd1', 'dual'}, 'STORAGE_MODE': {'db', 'csv', 'duo'},
    'PROXY_MODE': {'single', 'pool'}, 'LOG_LEVEL': {'DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'},
    'PHASE': {'1', '2', 'all'}, 'MODE': {'daily', 'adhoc'},
}
_SENSITIVE = re.compile(r'PASSWORD|SECRET|TOKEN|COOKIE|CREDENTIAL|API_KEY|USERNAME|PRIVATE_KEY')
_SCOPES = {
    'api_process': 'resolver_at_start',
    'cli_accessor': 'observed_cfg_calls_only',
    'launched_job': 'resolved_launch_options_only',
}


def utc_stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)


def redact_field(key: str, value, source: str, sensitive: bool = False) -> dict:
    if not isinstance(key, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', key):
        key = 'UNKNOWN_FIELD'
    safe = False
    if not sensitive and not _SENSITIVE.search(key):
        safe = (
            (key in SAFE_INTEGERS and type(value) is int and abs(value) <= 2**53 - 1)
            or (key in SAFE_BOOLEANS and type(value) is bool)
            or (key in SAFE_ENUMS and type(value) is str and value in SAFE_ENUMS[key])
        )
    field = {'key': key, 'source': source if source in SOURCES else 'unknown',
             'sensitive': not safe, 'present': value is not None and value != '' and value != [] and value != {}}
    if safe:
        field['value'] = value
    return field


def build_snapshot(consumer: str, fields: list[dict], captured_at: str | None = None) -> dict:
    if consumer not in CONSUMERS:
        raise ValueError('Unknown consumer')
    stamp = captured_at or utc_stamp()
    # Do not allow arbitrary strings into metadata or the digest.
    parsed = datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%S.%fZ')
    stamp = parsed.isoformat(timespec='milliseconds') + 'Z'
    clean = []
    for field in fields:
        item = redact_field(field['key'], field.get('value'), field['source'], field.get('sensitive', True))
        item['present'] = bool(field.get('present', False))
        clean.append(item)
    return {'schema_version': 1, 'consumer': consumer, 'captured_at': stamp,
            'scope': _SCOPES[consumer], 'unobservable': ['direct_imports', 'later_dynamic_reads', 'external_consumers'],
            'fields': sorted(deepcopy(clean), key=canonical_json)}


def digest_snapshot(snapshot: dict) -> str:
    return hashlib.sha256(canonical_json(snapshot).encode('ascii')).hexdigest()


def empty_consumer(consumer: str, status: str, reason: Reason) -> dict:
    return {'consumer': consumer, 'status': status, 'reason': reason, 'snapshot': None, 'digest': None}


def observed_consumer(snapshot: dict) -> dict:
    return {'consumer': snapshot['consumer'], 'status': 'observed', 'reason': None,
            'snapshot': snapshot, 'digest': digest_snapshot(snapshot)}
