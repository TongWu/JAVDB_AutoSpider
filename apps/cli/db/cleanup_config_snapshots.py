"""Delete expired diagnostic snapshots from Operations D1; dry-run by default."""
import argparse
import json

from javdb.infra.config import db_writes_forbidden
from javdb.infra.config_snapshot_capture import alert_unavailable, open_snapshot_connection
from javdb.storage.repos.config_snapshot_repo import ConfigSnapshotRepo


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Delete records whose fixed 90-day retention expired')
    args = parser.parse_args(argv)
    conn = None
    try:
        if db_writes_forbidden():
            raise RuntimeError('Writes forbidden')
        conn = open_snapshot_connection()
        count = ConfigSnapshotRepo(conn).cleanup(apply=args.apply)
        print(json.dumps({'expired': count, 'applied': args.apply, 'retention_days': 90}))
        return 0
    except Exception:
        try:
            alert_unavailable()
        except Exception:
            pass
        return 1
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


if __name__ == '__main__':
    raise SystemExit(main())
