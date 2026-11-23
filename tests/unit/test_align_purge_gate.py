"""The alignment purge must only touch codes whose upgrade qB accepted.

Before the fix ``run_alignment`` rclone-purged every lower-version folder in
the purge plan once ``_enqueue_qb_from_csv`` returned (it returned True even
when every add failed), and with enqueue disabled it purged with nothing
enqueued at all.

Acceptance alone is not enough either (a queued torrent can stall forever),
so the alignment run never purges: it schedules pending DedupRecords that the
dedup executor releases once the replacement completed.
"""
import contextlib
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from javdb.integrations.qb.uploader import service as qb_service
from javdb.integrations.rclone import manager as rclone_manager
from javdb.migrations.tools import align_inventory_with_moviehistory as mod

CODES = ('ABC-001', 'ABC-002')


@pytest.fixture
def purged(monkeypatch, temp_dir):
    """Wire run_alignment's dry-run path to fakes; return the scheduled codes list."""

    class FakeDetail:
        parse_success = True
        magnets = []

        def get_first_actor_name(self):
            return ''

        def get_first_actor_gender(self):
            return ''

        def get_first_actor_href(self):
            return ''

        def get_supporting_actors_json(self):
            return '[]'

    class _HistoryRepo:
        def load_history(self, **_kw):
            return {}

    class _OperationsRepo:
        def load_rclone_inventory(self):
            return {c: [{'VideoCode': c}] for c in CODES}

        def load_align_no_exact_match_codes(self):
            return set()

        def upsert_align_no_exact_match(self, *a, **k):
            pass

        def delete_align_no_exact_match(self, *a, **k):
            pass

    monkeypatch.setattr(mod, 'HistoryRepo', _HistoryRepo)
    monkeypatch.setattr(mod, 'OperationsRepo', _OperationsRepo)
    monkeypatch.setattr(mod, 'init_db', lambda *a, **k: None)
    monkeypatch.setattr(mod.movie_sleep_mgr, 'sleep', lambda *a, **k: None)
    monkeypatch.setattr(mod.spider_state, 'setup_proxy_pool', lambda **k: None)
    monkeypatch.setattr(mod.spider_state, 'initialize_request_handler', lambda: None)
    monkeypatch.setattr(mod, 'cfg', lambda key, default=None: temp_dir if key == 'REPORTS_DIR' else default)
    monkeypatch.setattr(mod, 'get_page_url', lambda page_num, custom_url=None: custom_url or 'https://javdb.com/search')
    monkeypatch.setattr(mod, '_fetch_html', lambda session, url, use_proxy: '<html></html>')
    monkeypatch.setattr(
        mod, 'parse_index_page',
        lambda html, page_num=1: SimpleNamespace(has_movie_list=True, movies=[SimpleNamespace(href='/v/x')]),
    )
    monkeypatch.setattr(mod, 'find_exact_video_code_match', lambda movies, code: movies[0])
    monkeypatch.setattr(mod, 'find_exact_entry_first_search_page', lambda movies, code: movies[0])
    monkeypatch.setattr(mod, 'parse_detail_page', lambda html: FakeDetail())
    monkeypatch.setattr(mod, 'extract_magnets', lambda payload, index='': {})
    monkeypatch.setattr(
        mod, 'build_alignment_upgrade_plan',
        lambda detail_href, video_code, magnet_links, inventory_entries: SimpleNamespace(
            qb_rows=[{'href': detail_href, 'video_code': video_code, 'subtitle': f'magnet:?xt={video_code}'}],
            purge_plan_rows=[{'video_code': video_code, 'source_path': f'old/{video_code}'}],
            chosen_upgrade_category='subtitle',
        ),
    )

    calls = []

    def fake_schedule(rows, detected_at, session_id, *, dry_run):
        calls.extend(r['video_code'] for r in rows)

    monkeypatch.setattr(mod, '_schedule_dedup_purges', fake_schedule)
    monkeypatch.setattr(
        rclone_manager, 'run_execute_inventory_purge_from_csv',
        lambda *a, **k: pytest.fail('alignment must not purge inline'),
    )
    return calls


def _args(temp_dir, *, enqueue_qb=True, execute_delete=True):
    return SimpleNamespace(
        dry_run=True, session_id=None, limit=0, codes='', output_dir=temp_dir,
        enqueue_qb=enqueue_qb, qb_category='', execute_delete=execute_delete,
        no_proxy=True, use_proxy=False, no_login=False, shuffle=False,
    )


def test_all_adds_fail_purges_nothing(monkeypatch, temp_dir, purged):
    monkeypatch.setattr(mod, '_enqueue_qb_from_csv', lambda *a, **k: (False, set()))
    assert mod.run_alignment(_args(temp_dir)) == 1
    assert purged == []


def test_partial_adds_purge_only_accepted_codes(monkeypatch, temp_dir, purged):
    monkeypatch.setattr(mod, '_enqueue_qb_from_csv', lambda *a, **k: (False, {'ABC-002'}))
    assert mod.run_alignment(_args(temp_dir)) == 1
    assert purged == ['ABC-002']


def test_all_adds_accepted_purges_everything(monkeypatch, temp_dir, purged):
    monkeypatch.setattr(mod, '_enqueue_qb_from_csv', lambda *a, **k: (True, set(CODES)))
    assert mod.run_alignment(_args(temp_dir)) == 0
    assert sorted(purged) == list(CODES)


def test_execute_delete_without_enqueue_is_refused(monkeypatch, temp_dir, purged):
    monkeypatch.setattr(mod, 'init_db', lambda *a, **k: pytest.fail('must refuse before any work'))
    assert mod.run_alignment(_args(temp_dir, enqueue_qb=False)) != 0
    assert purged == []


def test_enqueue_reports_only_codes_qb_accepted(monkeypatch):
    torrents = [
        {'magnet': 'm1', 'title': 'ABC-001 [Subtitle]', 'video_code': 'ABC-001'},
        {'magnet': 'm2', 'title': 'ABC-002 [Subtitle]', 'video_code': 'ABC-002'},
        {'magnet': 'm3', 'title': 'ABC-003 [Subtitle]', 'video_code': 'ABC-003'},
    ]
    monkeypatch.setattr(qb_service, 'initialize_proxy_helper', lambda _p: None)
    monkeypatch.setattr(qb_service, 'test_qbittorrent_connection', lambda _p: True)
    monkeypatch.setattr(qb_service, 'login_to_qbittorrent', lambda s, p: True)
    monkeypatch.setattr(qb_service, 'read_csv_file', lambda path: (torrents, True))
    monkeypatch.setattr(qb_service, 'get_existing_torrents', lambda s, p: {'m3'})
    monkeypatch.setattr(qb_service, 'is_torrent_exists', lambda magnet, existing: magnet in existing)
    monkeypatch.setattr(
        qb_service, 'add_torrent_to_qbittorrent',
        lambda session, magnet, title, **k: magnet == 'm1',
    )
    queued = []
    monkeypatch.setattr(qb_service, '_record_queued_acquisition',
                        lambda t, sid: queued.append((t['magnet'], sid)))

    ok, accepted = mod._enqueue_qb_from_csv('x.csv', use_proxy=False, session_id='S1')

    assert ok is False
    assert accepted == {'ABC-001', 'ABC-003'}
    # Only the new add gets a queued outcome row (as the qB uploader does).
    assert queued == [('m1', 'S1')]


@pytest.mark.parametrize("queued_result, retry_fails", [(False, False), (True, True)])
def test_enqueue_fails_when_a_queued_row_is_lost(monkeypatch, queued_result, retry_fails):
    """BFR-052: the alignment session is already committed, so the enqueue itself
    retries handed-off 'queued' rows, and fails when one is not written."""
    from javdb.storage.sessions import queued_retry
    torrents = [{'magnet': 'm1', 'title': 'ABC-001 [Subtitle]', 'video_code': 'ABC-001'}]
    monkeypatch.setattr(qb_service, 'initialize_proxy_helper', lambda _p: None)
    monkeypatch.setattr(qb_service, 'test_qbittorrent_connection', lambda _p: True)
    monkeypatch.setattr(qb_service, 'login_to_qbittorrent', lambda s, p: True)
    monkeypatch.setattr(qb_service, 'read_csv_file', lambda path: (torrents, True))
    monkeypatch.setattr(qb_service, 'get_existing_torrents', lambda s, p: set())
    monkeypatch.setattr(qb_service, 'is_torrent_exists', lambda magnet, existing: False)
    monkeypatch.setattr(qb_service, 'add_torrent_to_qbittorrent', lambda *a, **k: True)
    monkeypatch.setattr(qb_service, '_record_queued_acquisition', lambda t, sid: queued_result)
    retried = []

    def _retry(sid):
        retried.append(sid)
        if retry_fails:
            raise RuntimeError("D1 down")
        return 0
    monkeypatch.setattr(queued_retry, 'retry_failed_queued', _retry)

    ok, accepted = mod._enqueue_qb_from_csv('x.csv', use_proxy=False, session_id='S1')

    assert ok is False and accepted == {'ABC-001'}
    assert retried == ['S1']


def test_enqueue_dry_run_adds_nothing_and_records_nothing(monkeypatch):
    torrents = [{'magnet': 'm1', 'title': 'ABC-001 [Subtitle]', 'video_code': 'ABC-001'}]
    monkeypatch.setattr(qb_service, 'initialize_proxy_helper', lambda _p: None)
    monkeypatch.setattr(qb_service, 'test_qbittorrent_connection', lambda _p: True)
    monkeypatch.setattr(qb_service, 'login_to_qbittorrent', lambda s, p: True)
    monkeypatch.setattr(qb_service, 'read_csv_file', lambda path: (torrents, True))
    monkeypatch.setattr(qb_service, 'get_existing_torrents', lambda s, p: set())
    monkeypatch.setattr(qb_service, 'is_torrent_exists', lambda magnet, existing: False)
    added, queued = [], []
    monkeypatch.setattr(qb_service, 'add_torrent_to_qbittorrent',
                        lambda session, magnet, title, **k: added.append(magnet) or True)
    monkeypatch.setattr(qb_service, '_record_queued_acquisition',
                        lambda t, sid: queued.append(t['magnet']))

    ok, accepted = mod._enqueue_qb_from_csv('x.csv', use_proxy=False, session_id='S1', dry_run=True)

    assert ok is True and accepted == set()
    assert added == [] and queued == []


HASH = 'a' * 40
FOLDER = '/2026/A/ABC-001 [有码-无字]'


@pytest.mark.usefixtures("rclone_root_present")
@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_scheduled_purge_waits_for_upgrade_to_complete(
    mock_run, _export, _dn, monkeypatch, tmp_path, acquisition_outcome_conn,
):
    """Enqueue -> schedule -> executor holds while queued, purges once completed."""
    from javdb.integrations.rclone.manager import service as rclone_service
    from javdb.ops.reconcile.models import AcquisitionOutcomeRecord  # noqa: F401  (import order)
    from javdb.spider.services.dedup_store import load_dedup_csv
    from javdb.storage.repos.acquisition_outcome_repo import AcquisitionOutcomeRepo

    repo = AcquisitionOutcomeRepo(acquisition_outcome_conn)

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr('javdb.ops.reconcile.service.open_outcome_repo', fake_open)
    monkeypatch.setattr('javdb.ops.reconcile.persistence.open_outcome_repo', fake_open)
    monkeypatch.setattr(qb_service, 'initialize_proxy_helper', lambda _p: None)
    monkeypatch.setattr(qb_service, 'test_qbittorrent_connection', lambda _p: True)
    monkeypatch.setattr(qb_service, 'login_to_qbittorrent', lambda s, p: True)
    monkeypatch.setattr(qb_service, 'read_csv_file', lambda path: ([{
        'magnet': f'magnet:?xt=urn:btih:{HASH}', 'title': 'ABC-001 [Subtitle]',
        'video_code': 'ABC-001', 'href': '/v/x', 'type': 'subtitle',
    }], True))
    monkeypatch.setattr(qb_service, 'get_existing_torrents', lambda s, p: set())
    monkeypatch.setattr(qb_service, 'add_torrent_to_qbittorrent', lambda *a, **k: True)
    mock_run.return_value = MagicMock(returncode=0)

    detected_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    ok, accepted = mod._enqueue_qb_from_csv('x.csv', use_proxy=False)
    assert ok and accepted == {'ABC-001'}
    assert repo.get(HASH).state == 'queued'

    mod._schedule_dedup_purges([{
        'video_code': 'ABC-001', 'source_path': FOLDER, 'existing_sensor': '有码',
        'existing_subtitle': '无字', 'new_torrent_category': 'subtitle',
        'reason': 'parsed_better_version',
    }], detected_at, None, dry_run=False)

    dedup_csv = str(tmp_path / 'dedup.csv')
    [rec] = load_dedup_csv(dedup_csv)
    assert (rec['VideoCode'], rec['ExistingGdrivePath'], rec['ExistingSensor'],
            rec['ExistingSubtitle'], rec['NewTorrentCategory'], rec['DateTimeDetected'],
            rec['is_deleted']) == (
        'ABC-001', FOLDER, '有码', '无字', 'subtitle', detected_at, 'False')
    mock_run.assert_not_called()  # nothing purged by the alignment run itself

    # Accepted but still queued: the executor holds it.
    assert rclone_service.run_execute_from_csv(dedup_csv, dry_run=False) == 0
    mock_run.assert_not_called()
    assert load_dedup_csv(dedup_csv)[0]['is_deleted'] == 'False'

    repo.mark_state(HASH, 'completed', completed_at='2099-01-01T00:00:00Z')
    assert rclone_service.run_execute_from_csv(dedup_csv, dry_run=False) == 0
    mock_run.assert_called()
    assert load_dedup_csv(dedup_csv)[0]['is_deleted'] == 'True'
