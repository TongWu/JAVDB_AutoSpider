"""The purge executors check RCLONE_FOLDER_PATH's folder exists before purging.

rclone_purge counts "directory not found" as already purged, so a wrong or
unset root must stop the run before any record is marked deleted.
"""

import csv
from unittest.mock import MagicMock, patch

import pytest

import javdb.integrations.rclone.manager.service as rm
from javdb.spider.services.dedup_store import append_dedup_record, load_dedup_csv
from javdb.spider.services.dedup_types import DedupRecord

NOT_FOUND = MagicMock(returncode=3, stdout='', stderr='directory not found')


@pytest.fixture
def dedup_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(rm, 'get_configured_drive_name', lambda: 'gdrive')
    monkeypatch.setattr(rm, 'export_dedup_history', lambda *a, **k: None)
    monkeypatch.setattr(rm, '_has_live_keeper', lambda *a, **k: True)
    monkeypatch.setattr(rm, '_keeper_confirmed_on_remote', lambda *a, **k: True)
    path = str(tmp_path / 'dedup.csv')
    append_dedup_record(path, DedupRecord('A-001', 's', 'sub', '2026/A/A-001', 100, '', 'r', 't', 'False', ''))
    return path


def _purges(mock_run):
    return [c.args[0] for c in mock_run.call_args_list if c.args[0][:2] == ['rclone', 'purge']]


@pytest.mark.parametrize('root, stat_result', [('JAV-Sync', NOT_FOUND), ('', None)])
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_dedup_executor_refuses_when_root_missing(mock_run, dedup_csv, monkeypatch, root, stat_result):
    monkeypatch.setattr(rm, 'get_configured_root_folder', lambda: root)
    mock_run.return_value = stat_result or MagicMock(returncode=0)
    marked = MagicMock()
    monkeypatch.setattr('javdb.spider.services.dedup_store.mark_records_deleted', marked)

    assert rm.run_execute_from_csv(dedup_csv, dry_run=False) == 1

    assert _purges(mock_run) == []
    marked.assert_not_called()
    assert load_dedup_csv(dedup_csv)[0]['is_deleted'] == 'False'


@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_dedup_executor_refuses_when_root_is_a_file(mock_run, dedup_csv, monkeypatch):
    monkeypatch.setattr(rm, 'get_configured_root_folder', lambda: 'JAV-Sync')
    mock_run.return_value = MagicMock(returncode=0, stdout='{"Path":"JAV-Sync","IsDir":false}')

    assert rm.run_execute_from_csv(dedup_csv, dry_run=False) == 1
    assert _purges(mock_run) == []
    assert load_dedup_csv(dedup_csv)[0]['is_deleted'] == 'False'


@pytest.mark.parametrize('stdout', ['', 'not json', 'null'])
def test_root_check_rejects_unparseable_stat(stdout):
    with patch('subprocess.run', return_value=MagicMock(returncode=0, stdout=stdout, stderr='')):
        assert rm._configured_root_on_remote('gdrive', 'JAV-Sync', context='t') is False


@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_dedup_executor_purges_under_existing_root(mock_run, dedup_csv, monkeypatch):
    monkeypatch.setattr(rm, 'get_configured_root_folder', lambda: 'JAV-Sync')
    mock_run.return_value = MagicMock(returncode=0, stdout='{"Path":"JAV-Sync","IsDir":true}')

    assert rm.run_execute_from_csv(dedup_csv, dry_run=False) == 0

    assert ['rclone', 'lsjson', '--stat', 'gdrive:JAV-Sync'] in [c.args[0] for c in mock_run.call_args_list]
    assert _purges(mock_run) == [['rclone', 'purge', 'gdrive:JAV-Sync/2026/A/A-001']]
    assert load_dedup_csv(dedup_csv)[0]['is_deleted'] == 'True'


@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_dedup_executor_dry_run_skips_root_check(mock_run, dedup_csv, monkeypatch):
    monkeypatch.setattr(rm, 'get_configured_root_folder', lambda: '')

    assert rm.run_execute_from_csv(dedup_csv, dry_run=True) == 0
    mock_run.assert_not_called()


@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_inventory_purge_refuses_when_root_missing(mock_run, tmp_path, monkeypatch):
    monkeypatch.setattr(rm, 'get_configured_drive_name', lambda: 'gdrive')
    monkeypatch.setattr(rm, 'get_configured_root_folder', lambda: 'JAV-Sync')
    mock_run.return_value = NOT_FOUND
    plan = tmp_path / 'plan.csv'
    with open(plan, 'w', newline='', encoding='utf-8') as f:
        csv.writer(f).writerows([['source_path'], ['2026/A/A-001']])

    assert rm.run_execute_inventory_purge_from_csv(str(plan), dry_run=False) == 1
    assert _purges(mock_run) == []
