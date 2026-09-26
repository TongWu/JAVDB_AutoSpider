"""Insert-only diagnostic evidence; production callers supply Operations D1."""
from __future__ import annotations

from datetime import datetime
import json
import time

from javdb.infra.config_snapshot import CONSUMERS, build_snapshot, canonical_json, digest_snapshot, empty_consumer, utc_stamp

RETENTION_SECONDS = 90 * 86400


class ConfigSnapshotRepo:
    def __init__(self, conn):
        self.conn = conn

    @staticmethod
    def _decode(row) -> dict | None:
        consumer = None
        try:
            consumer = row['consumer']
            if consumer not in CONSUMERS:
                return None
            if (row['status'] == 'unobservable' and row['reason'] == 'not_observed_in_this_process'
                    and row['snapshot_json'] is None and row['digest'] is None):
                return empty_consumer(consumer, 'unobservable', 'not_observed_in_this_process')
            if row['status'] != 'captured' or row['reason'] is not None:
                raise ValueError('Invalid evidence state')
            raw = json.loads(row['snapshot_json'])
            snapshot = build_snapshot(consumer, raw['fields'], raw['captured_at'])
            if canonical_json(raw) != canonical_json(snapshot) or row['digest'] != digest_snapshot(snapshot):
                raise ValueError('Invalid evidence payload')
            return {'consumer': consumer, 'status': 'captured', 'reason': None,
                    'snapshot': snapshot, 'digest': row['digest']}
        except Exception:
            return (empty_consumer(consumer, 'snapshot_unavailable', 'invalid_evidence')
                    if consumer in CONSUMERS else None)

    def insert_unobservable(self, job_id: str, consumer: str) -> dict:
        if consumer not in CONSUMERS:
            raise ValueError('Unknown consumer')
        stamp = utc_stamp()
        expiry = int(datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()) + RETENTION_SECONDS
        self.conn.execute(
            """INSERT INTO ConfigSnapshots VALUES (?, ?, ?, ?, 'unobservable',
            'not_observed_in_this_process', NULL, NULL) ON CONFLICT(job_id, consumer) DO NOTHING""",
            (job_id, consumer, stamp, expiry),
        )
        row = self.conn.execute(
            'SELECT consumer, status, reason, snapshot_json, digest FROM ConfigSnapshots WHERE job_id = ? AND consumer = ?',
            (job_id, consumer),
        ).fetchone()
        if row is None:
            raise RuntimeError('Snapshot acknowledgement missing')
        retained = self._decode(row)
        if retained is None or retained['status'] != 'unobservable':
            return empty_consumer(consumer, 'snapshot_unavailable', 'invalid_evidence')
        return retained

    def insert(self, job_id: str, snapshot: dict) -> dict:
        snapshot = build_snapshot(snapshot['consumer'], snapshot['fields'], snapshot['captured_at'])
        stamp = snapshot['captured_at']
        epoch = int(datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp())
        canonical = canonical_json(snapshot)
        digest = digest_snapshot(snapshot)
        self.conn.execute(
            '''INSERT INTO ConfigSnapshots
            (job_id, consumer, captured_at, expires_at, status, reason, snapshot_json, digest)
            VALUES (?, ?, ?, ?, 'captured', NULL, ?, ?)
            ON CONFLICT(job_id, consumer) DO NOTHING''',
            (job_id, snapshot['consumer'], stamp, epoch + RETENTION_SECONDS,
             canonical, digest),
        )
        row = self.conn.execute(
            'SELECT consumer, status, reason, snapshot_json, digest FROM ConfigSnapshots WHERE job_id = ? AND consumer = ?',
            (job_id, snapshot['consumer']),
        ).fetchone()
        if row is None:
            raise RuntimeError('Snapshot acknowledgement missing')
        retained = self._decode(row)
        # ON CONFLICT can acknowledge a no-op, not this attempted observation.
        if (retained is None or retained['status'] != 'captured' or retained['digest'] != digest
                or canonical_json(retained['snapshot']) != canonical):
            return empty_consumer(snapshot['consumer'], 'snapshot_unavailable', 'invalid_evidence')
        return retained

    def insert_many(self, job_id: str, snapshots: dict[str, dict | None]) -> dict[str, dict]:
        """Atomically retain independent consumer observations in one D1 batch.

        Each consumer keeps its own insert/readback pair, so a conflicting or
        malformed retained row degrades only that consumer after the shared D1
        acknowledgement.  The caller owns the connection lifetime.
        """
        plans = []
        statements = []
        for consumer, snapshot in snapshots.items():
            if consumer not in CONSUMERS:
                raise ValueError('Unknown consumer')
            if snapshot is None:
                stamp = utc_stamp()
                expiry = int(datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()) + RETENTION_SECONDS
                statements.extend([
                    ("""INSERT INTO ConfigSnapshots VALUES (?, ?, ?, ?, 'unobservable',
                    'not_observed_in_this_process', NULL, NULL) ON CONFLICT(job_id, consumer) DO NOTHING""",
                     (job_id, consumer, stamp, expiry)),
                    ('SELECT consumer, status, reason, snapshot_json, digest FROM ConfigSnapshots WHERE job_id = ? AND consumer = ?',
                     (job_id, consumer)),
                ])
                plans.append((consumer, 'unobservable', None, None))
                continue
            canonical_snapshot = build_snapshot(snapshot['consumer'], snapshot['fields'], snapshot['captured_at'])
            if canonical_snapshot['consumer'] != consumer:
                raise ValueError('Snapshot consumer mismatch')
            stamp = canonical_snapshot['captured_at']
            epoch = int(datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp())
            canonical = canonical_json(canonical_snapshot)
            digest = digest_snapshot(canonical_snapshot)
            statements.extend([
                ('''INSERT INTO ConfigSnapshots
                (job_id, consumer, captured_at, expires_at, status, reason, snapshot_json, digest)
                VALUES (?, ?, ?, ?, 'captured', NULL, ?, ?)
                ON CONFLICT(job_id, consumer) DO NOTHING''',
                 (job_id, consumer, stamp, epoch + RETENTION_SECONDS, canonical, digest)),
                ('SELECT consumer, status, reason, snapshot_json, digest FROM ConfigSnapshots WHERE job_id = ? AND consumer = ?',
                 (job_id, consumer)),
            ])
            plans.append((consumer, 'captured', canonical, digest))

        cursors = self.conn.batch_execute(statements)
        if len(cursors) != len(statements):
            raise RuntimeError('Snapshot batch acknowledgement incomplete')

        retained = {}
        for index, (consumer, status, canonical, digest) in enumerate(plans):
            row = cursors[index * 2 + 1].fetchone()
            decoded = self._decode(row) if row is not None else None
            if status == 'unobservable':
                retained[consumer] = (
                    decoded if decoded is not None and decoded['status'] == 'unobservable'
                    else empty_consumer(consumer, 'snapshot_unavailable', 'invalid_evidence')
                )
            else:
                retained[consumer] = (
                    decoded if decoded is not None and decoded['status'] == 'captured'
                    and decoded['digest'] == digest
                    and canonical_json(decoded['snapshot']) == canonical
                    else empty_consumer(consumer, 'snapshot_unavailable', 'invalid_evidence')
                )
        return retained

    def read(self, job_id: str, now: int | None = None) -> list[dict]:
        now = int(time.time()) if now is None else now
        rows = self.conn.execute(
            'SELECT consumer, status, reason, snapshot_json, digest FROM ConfigSnapshots WHERE job_id = ? AND expires_at > ? ORDER BY consumer',
            (job_id, now),
        ).fetchall()
        return [decoded for row in rows if (decoded := self._decode(row)) is not None]

    def cleanup(self, now: int | None = None, *, apply: bool = False) -> int:
        now = int(time.time()) if now is None else now
        row = self.conn.execute('SELECT COUNT(*) AS count FROM ConfigSnapshots WHERE expires_at <= ?', (now,)).fetchone()
        count = row['count']
        if apply:
            self.conn.execute('DELETE FROM ConfigSnapshots WHERE expires_at <= ?', (now,))
        return count
