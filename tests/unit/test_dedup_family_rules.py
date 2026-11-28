"""Spider-time dedup keeps one 中字 copy per family (有码 / 无码).

Run against both the Rust implementation and the pure-Python fallback.
Regression: AdHoc run #76 (2026-11-19) parsed zero magnets, the old
"Sensor upgrade" rule read that as a 无码 torrent, and 121 无码破解
folders were purged.
"""
import pytest

import javdb.spider.services.dedup_query as dedup_query
from javdb.spider.services.dedup_query import check_dedup_upgrade
from javdb.spider.services.dedup_types import RcloneEntry

YOUMA_WUZI = RcloneEntry('ABC-123', '有码', '无字', 'youma-wuzi', 1000, 1, 't')
YOUMA_ZHONGZI = RcloneEntry('ABC-123', '有码', '中字', 'youma-zhongzi', 1000, 1, 't')
POJIE_WUZI = RcloneEntry('ABC-123', '无码破解', '无字', 'pojie-wuzi', 1000, 1, 't')
POJIE_ZHONGZI = RcloneEntry('ABC-123', '无码破解', '中字', 'pojie-zhongzi', 1000, 1, 't')
WUMA_WUZI = RcloneEntry('ABC-123', '无码', '无字', 'wuma-wuzi', 1000, 1, 't')
ALL = [YOUMA_WUZI, YOUMA_ZHONGZI, POJIE_WUZI, POJIE_ZHONGZI, WUMA_WUZI]


def _types(**on):
    t = dict.fromkeys(('subtitle', 'no_subtitle', 'hacked_subtitle', 'hacked_no_subtitle'), False)
    t.update(on)
    return t


@pytest.fixture(params=['rust', 'python'])
def impl(request, monkeypatch):
    if request.param == 'python':
        monkeypatch.setattr(dedup_query, 'RUST_DEDUP_AVAILABLE', False)
    elif not dedup_query.RUST_DEDUP_AVAILABLE:
        pytest.skip('Rust core not installed')
    return request.param


def _deleted(types, entries=ALL):
    return sorted(r.existing_gdrive_path for r in check_dedup_upgrade('ABC-123', types, entries))


def test_no_torrents_deletes_nothing(impl):
    assert _deleted(_types()) == []


def test_youma_no_subtitle_deletes_nothing(impl):
    # 有码无字: keeps every 无码 copy and the 有码中字; same-category quality
    # replacement is size-based and lives in check_redownload_dedup_upgrade.
    assert _deleted(_types(no_subtitle=True)) == []


def test_hacked_no_subtitle_deletes_nothing(impl):
    assert _deleted(_types(hacked_no_subtitle=True)) == []


def test_youma_subtitle_replaces_only_youma_wuzi(impl):
    assert _deleted(_types(subtitle=True)) == ['youma-wuzi']


def test_hacked_subtitle_replaces_only_wuma_family_wuzi(impl):
    assert _deleted(_types(hacked_subtitle=True)) == ['pojie-wuzi', 'wuma-wuzi']


def test_both_subtitles_replace_wuzi_in_each_family(impl):
    records = check_dedup_upgrade('ABC-123', _types(subtitle=True, hacked_subtitle=True), ALL)
    by_path = {r.existing_gdrive_path: r for r in records}
    assert sorted(by_path) == ['pojie-wuzi', 'wuma-wuzi', 'youma-wuzi']
    assert by_path['youma-wuzi'].new_torrent_category == '中字'
    assert by_path['pojie-wuzi'].new_torrent_category == '中字-破解'
    assert 'Subtitle upgrade' in by_path['wuma-wuzi'].deletion_reason
