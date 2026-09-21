"""Bounded backup expectations and D1 observations; never reads a SQLite mirror."""
import hashlib
import json
import sqlite3
import time

MAX_SQL_BYTES = 64 * 1024 * 1024
MAX_ROWS = 100_000
DATABASES = ('history', 'reports', 'operations')
REQUIRED = {
    'history': {'MovieHistory', 'TorrentHistory', 'PendingMovieHistoryWrites',
                'PendingTorrentHistoryWrites'},
    'reports': {'ReportSessions', 'ReportMovies', 'ReportTorrents'},
    'operations': {'DedupRecords', 'PikpakHistory', 'RcloneInventory'},
}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def inspect_database(query):
    """Inspect a query callable returning dictionaries, with bounded projections."""
    schema = query("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL "
                   "AND name NOT GLOB 'sqlite_*' AND name NOT GLOB '_cf_*' ORDER BY type, name")
    if any(r['type'] not in ('table', 'index') or 'CREATE VIRTUAL TABLE' in r['sql'].upper()
           for r in schema):
        raise ValueError('Unsupported schema object')
    counts, columns, projections = {}, {}, {}
    for row in schema:
        if row['type'] != 'table':
            continue
        name = row['name']
        counts[name] = query(f'SELECT COUNT(*) AS n FROM {quote(name)}')[0]['n']
        columns[name] = [c['name'] for c in query(f'PRAGMA table_info({quote(name)})')]
        wanted = [c for c in columns[name] if c in ('SessionId', 'ApplyState')]
        if name in REQUIRED['history']:
            wanted = [c for c in ('Id', 'Href', 'MovieHistoryId', 'SessionId', 'ApplyState',
                                  'SubtitleIndicator', 'CensorIndicator') if c in columns[name]]
        elif name == 'ReportSessions':
            wanted = [c for c in ('Id', 'Status', 'WriteMode') if c in columns[name]]
        elif name == 'ReportMovies':
            wanted = [c for c in ('Id', 'SessionId') if c in columns[name]]
        elif name == 'ReportTorrents':
            wanted = [c for c in ('Id', 'ReportMovieId') if c in columns[name]]
        if wanted:
            if counts[name] > MAX_ROWS:
                raise ValueError('Invariant projection budget exceeded')
            projections[name] = query('SELECT ' + ','.join(map(quote, wanted)) +
                                      f' FROM {quote(name)} LIMIT {MAX_ROWS + 1}')
            if len(projections[name]) != counts[name]:
                raise ValueError('Incomplete or changing invariant projection')
    canonical = json.dumps(schema, sort_keys=True, separators=(',', ':')).encode()
    return {'ddl_sha256': digest(canonical), 'ddl_objects': {
                r['type'] + ':' + r['name']: digest(r['sql'].encode()) for r in schema},
            'row_counts': counts, 'columns': columns, 'projections': projections,
            'foreign_key_violations': len(query('PRAGMA foreign_key_check'))}


def inspect_sql(sql):
    """Interpret a supported SQL dump in fresh memory, solely as expectations."""
    if len(sql.encode()) > MAX_SQL_BYTES:
        raise ValueError('SQL size budget exceeded')
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    deadline = time.monotonic() + 30
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)

    def authorize(action, arg1, arg2, db, trigger):
        allowed = action in (sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX,
                             sqlite3.SQLITE_INSERT, sqlite3.SQLITE_READ,
                             sqlite3.SQLITE_SELECT, sqlite3.SQLITE_REINDEX)
        allowed |= action == sqlite3.SQLITE_UPDATE and arg1 == 'sqlite_master'
        allowed |= action == sqlite3.SQLITE_DELETE and arg1 == 'sqlite_sequence'
        allowed |= action == sqlite3.SQLITE_PRAGMA and arg1 == 'defer_foreign_keys'
        return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY

    try:
        conn.set_authorizer(authorize)
        conn.executescript(sql)
        conn.set_authorizer(None)
        result = inspect_database(lambda q: [dict(r) for r in conn.execute(q)])
        if not result['row_counts']:
            raise ValueError('Empty SQL artifact')
        return result
    except sqlite3.Error as exc:
        raise ValueError('Unsupported or invalid SQL artifact') from exc
    finally:
        conn.close()


def public_snapshot(snapshot):
    """Exclude row projections and raw DDL from persisted evidence."""
    return {k: v for k, v in snapshot.items() if k not in ('projections', 'columns')}


def check_invariants(databases):
    checks = []

    def check(name, count, status='failed'):
        checks.append({'name': name, 'status': status if count else 'passed', 'count': count})

    sessions_rows = databases['reports']['projections'].get('ReportSessions', [])
    sessions = {r.get('Id'): r for r in sessions_rows}
    movies = {r.get('Id') for r in databases['reports']['projections'].get('ReportMovies', [])}
    required_columns = {
        'ReportSessions': {'Id', 'Status', 'WriteMode'},
        'ReportMovies': {'Id', 'SessionId'}, 'ReportTorrents': {'Id', 'ReportMovieId'},
        'MovieHistory': {'Id', 'Href', 'SessionId'},
        'TorrentHistory': {'MovieHistoryId', 'SubtitleIndicator', 'CensorIndicator', 'SessionId'},
        'PendingMovieHistoryWrites': {'SessionId', 'Href', 'ApplyState'},
        'PendingTorrentHistoryWrites': {'SessionId', 'Href', 'ApplyState', 'SubtitleIndicator', 'CensorIndicator'},
    }
    history = databases['history']['projections']
    history_movies = {r.get('Id'): r.get('Href') for r in history.get('MovieHistory', [])}
    movie_hrefs = set(history_movies.values())
    torrent_keys = {(history_movies.get(r.get('MovieHistoryId')), r.get('SubtitleIndicator'),
                     r.get('CensorIndicator')) for r in history.get('TorrentHistory', [])}
    for db, snapshot in databases.items():
        check(db + '.required_tables', len(REQUIRED[db] - snapshot['row_counts'].keys()))
        check(db + '.foreign_keys', snapshot['foreign_key_violations'])
        for table, cols in snapshot['columns'].items():
            check(f'{db}.{table}.required_columns', len(required_columns.get(table, set()) - set(cols)))
        for table, rows in snapshot['projections'].items():
            label = f'{db}.{table}'
            if table == 'ReportSessions':
                check(label + '.lifecycle', sum(
                    r.get('Status') not in ('in_progress', 'finalizing', 'committed', 'failed') or
                    r.get('WriteMode') != 'pending' or not isinstance(r.get('Id'), str) or not r['Id']
                    for r in rows))
            if db == 'history' and table == 'TorrentHistory':
                check(label + '.parent', sum(r.get('MovieHistoryId') not in history_movies for r in rows))
            if table == 'ReportTorrents':
                check(label + '.parent', sum(r.get('ReportMovieId') not in movies for r in rows))
            if 'SessionId' not in snapshot['columns'][table]:
                continue
            nullable = table not in ('ReportMovies', 'PendingMovieHistoryWrites', 'PendingTorrentHistoryWrites')
            null_count = sum(r['SessionId'] is None for r in rows)
            if nullable:
                check(label + '.legacy_null_session', null_count, 'unverifiable')
            check(label + '.session', sum(
                (r['SessionId'] is not None or not nullable) and r['SessionId'] not in sessions for r in rows))
            if db == 'history' and table in ('PendingMovieHistoryWrites', 'PendingTorrentHistoryWrites'):
                if table == 'PendingMovieHistoryWrites':
                    missing = sum(r.get('ApplyState') == 'applied' and r.get('Href') not in movie_hrefs for r in rows)
                else:
                    missing = sum(r.get('ApplyState') == 'applied' and
                                  (r.get('Href'), r.get('SubtitleIndicator'), r.get('CensorIndicator'))
                                  not in torrent_keys for r in rows)
                check(label + '.applied_history', missing)
                check(label + '.apply_state', sum(r.get('ApplyState') not in ('pending', 'applied') for r in rows))
                check(label + '.terminal', sum(sessions.get(r['SessionId'], {}).get('Status')
                                              in ('committed', 'failed') for r in rows))
    return checks
