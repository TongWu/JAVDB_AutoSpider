"""LTX (AI-restored) magnets: classification, ranking and upgrade of old picks."""

from types import SimpleNamespace
from urllib.parse import quote

import pytest

from javdb.parsing import magnet_categorize as mc
from javdb.pipeline.models import ParsedMovie
from javdb.pipeline.planner import build_alignment_upgrade_plan, build_spider_ingestion_plan
from javdb.pipeline.policies import check_redownload_upgrade
from javdb.quality.collector import _build_context
from javdb.spider.services.dedup_types import RcloneEntry


@pytest.fixture(params=['python', 'rust'])
def categorize(request):
    """Both implementations must agree: production is Rust, runner-ups are Python."""
    if request.param == 'python':
        return mc._python_categorize
    if not mc.RUST_MAGNET_AVAILABLE:
        pytest.skip("javdb.rust_core wheel not installed")
    return mc._rust_extract_magnets


def _m(name, size='5GB', tags=('高清',)):
    return {'href': name, 'name': name, 'tags': list(tags), 'size': size,
            'file_count': 1, 'timestamp': '2026-12-01'}


# Names copied from live JavDB pages (2026-12-24).
@pytest.mark.parametrize('name', [
    'ADN-796-LTX', 'ADN-796 LTX', 'SNOS-535-LTX-无水印', 'MIMK-267-4K60-LTX',
    'DASS-787-U.LTX模型破解.torrent', 'ADN-796-LTX.无码破解.LTX模型破解.torrent',
    'CAWD-900_jasna-0.11.3_ltx_wm.mp4', 'ABF-308.restored',
    'MIDA-459-uncensored-HD', '[无码破解] MIMK-267 石川澪.mp4',
])
def test_new_hacked_names_are_hacked_no_subtitle(categorize, name):
    result = categorize([_m(name)])
    assert result['hacked_no_subtitle'] == name
    assert result['no_subtitle'] == ''


@pytest.mark.parametrize('name', ['MNGS-067-UC.LTX模型破解.torrent', '[LTX模型破解]JUR-897-UC'])
def test_uc_ltx_names_are_hacked_subtitle(categorize, name):
    assert categorize([_m(name)])['hacked_subtitle'] == name


@pytest.mark.parametrize('name', [
    'ABC-123-LTX', 'ABF-308.restored', 'MIDA-459-uncensored-HD', '[无码破解] MIMK-267 石川澪.mp4',
])
def test_subtitle_tag_on_unmarked_hack_means_hacked_subtitle(categorize, name):
    result = categorize([_m(name, tags=('高清', '字幕'))])
    assert result['hacked_subtitle'] == name
    assert result['subtitle'] == ''


@pytest.mark.parametrize('name', [
    'JUR-615-AI', 'ALTX-123', 'LTXA-123', 'Vixen.26.01.02.Faith.Restored.XXX.1080p',
])
def test_unrelated_names_stay_no_subtitle(categorize, name):
    assert categorize([_m(name)])['no_subtitle'] == name


def test_ltx_beats_larger_and_higher_resolution_ordinary_hack(categorize):
    result = categorize([
        _m('MIMK-267-UC.无码破解.torrent', '5.32GB'),
        _m('MIMK-267-UC-4K.无码破解.torrent', '20GB'),
        _m('MIMK-267-UC.LTX模型破解.torrent', '3.63GB'),
    ])
    assert result['hacked_subtitle'] == 'MIMK-267-UC.LTX模型破解.torrent'


def test_ltx_size_in_terabytes_counts(categorize):
    result = categorize([_m('MIKR-082 LTX', '1.2TB'), _m('MIKR-082-U-4K.无码破解.torrent', '20GB')])
    assert result['hacked_no_subtitle'] == 'MIKR-082 LTX'


def test_ltx_without_size_gets_no_preference(categorize):
    result = categorize([_m('MIKR-082 LTX', ''), _m('MIKR-082-U.无码破解.torrent')])
    assert result['hacked_no_subtitle'] == 'MIKR-082-U.无码破解.torrent'


def test_subtitled_hack_still_beats_unsubtitled_ltx(categorize):
    result = categorize([_m('MNGS-060-UC.无码破解.torrent'), _m('MNGS-060-LTX.无码破解.torrent', '10GB')])
    assert result['hacked_subtitle'] == 'MNGS-060-UC.无码破解.torrent'
    assert result['hacked_no_subtitle'] == ''


# --- Upgrading an already downloaded ordinary hack -------------------------

HREF = '/v/abc'
OLD = 'magnet:?xt=urn:btih:1&dn=[javdb.com]ABC-123-UC.无码破解.torrent'
LTX = 'magnet:?xt=urn:btih:2&dn=[javdb.com]ABC-123-UC.LTX模型破解.torrent'


def _history(magnet, size='5GB', key=(1, 0), category='hacked_subtitle'):
    return {HREF: {'video_code': 'ABC-123', 'torrent_types': [category],
                   'torrents': {key: {'MagnetUri': magnet, 'Size': size}}}}


def _links(magnet, size, category='hacked_subtitle'):
    return {category: magnet, f'size_{category}': size}


def test_smaller_ltx_upgrades_ordinary_hack():
    assert check_redownload_upgrade(HREF, _history(OLD), _links(LTX, '4GB')) == ['hacked_subtitle']


def test_url_encoded_dn_is_recognised():
    encoded = 'magnet:?xt=urn:btih:2&dn=' + quote('[LTX模型破解]JUR-897-UC')
    assert '%5BLTX' in encoded
    assert check_redownload_upgrade(HREF, _history(OLD), _links(encoded, '4GB')) == ['hacked_subtitle']
    assert check_redownload_upgrade(HREF, _history(encoded), _links(OLD, '20GB')) == []


def test_ltx_is_not_upgraded_again_by_similar_ltx():
    assert check_redownload_upgrade(HREF, _history(LTX), _links(LTX, '5GB')) == []


def test_larger_ordinary_hack_never_replaces_ltx():
    assert check_redownload_upgrade(HREF, _history(LTX), _links(OLD, '20GB')) == []


def test_much_larger_ltx_still_replaces_ltx_by_size():
    assert check_redownload_upgrade(HREF, _history(LTX), _links(LTX, '10GB')) == ['hacked_subtitle']


def test_ltx_without_size_does_not_upgrade():
    assert check_redownload_upgrade(HREF, _history(OLD), _links(LTX, '')) == []


def test_ltx_inside_info_hash_is_not_ltx():
    base32 = 'magnet:?xt=urn:btih:AAAA2LTX2AAAAAAAAAAAAAAAAAAAAAAA&dn=ABC-123-UC'
    assert check_redownload_upgrade(HREF, _history(OLD), _links(base32, '5GB')) == []


def _plan(new_magnet, new_size, history=None):
    movie = ParsedMovie(
        href=HREF, video_code='ABC-123', page_num=1, actor_name='',
        magnet_links={'hacked_subtitle': new_magnet},
        size_links={'hacked_subtitle': new_size},
        entry={'video_code': 'ABC-123', 'rate': '4.8', 'comment_number': '120'},
    )
    folders = [
        RcloneEntry(video_code='ABC-123', sensor_category='无码破解', subtitle_category=sub,
                    folder_path=f'drive:/ABC-123/{sub}', folder_size=1024 ** 3,
                    file_count=1, scan_datetime='2026-12-01 00:00:00')
        for sub in ('中字', '无字')
    ]
    return build_spider_ingestion_plan(
        movie, history_data=_history(OLD) if history is None else history, phase=1, rclone_entries=folders,
        enable_dedup=True, enable_redownload=True,
    )


def test_ltx_upgrade_downloads_but_deletes_no_gdrive_folder():
    # 20GB: also passes the size rule, which on its own would queue a deletion.
    plan = _plan(LTX, '20GB')
    assert plan.new_magnet_links == {'hacked_subtitle': LTX}
    assert plan.dedup_records == []


@pytest.mark.parametrize('magnet,queues', [(LTX, False), (OLD, True)])
def test_first_subtitled_copy_queues_deletion_unless_ltx(magnet, queues):
    plan = _plan(magnet, '5GB', history={})
    assert plan.new_magnet_links == {'hacked_subtitle': magnet}
    assert bool(plan.dedup_records) is queues


@pytest.mark.parametrize('magnet,purges', [(LTX, 0), (OLD, 1)])
def test_alignment_enqueues_ltx_without_a_purge_row(magnet, purges):
    plan = build_alignment_upgrade_plan(
        detail_href=HREF, video_code='ABC-123', magnet_links={'hacked_subtitle': magnet},
        inventory_entries=[{'sensor_category': '无码破解', 'subtitle_category': '无字',
                            'folder_path': '/old', 'folder_size': 1}],
    )
    assert plan.chosen_upgrade_categories == ['hacked_subtitle']
    assert len(plan.purge_plan_rows) == purges


def test_quality_context_sees_the_plain_category():
    outcome = SimpleNamespace(href=HREF, video_code='ABC-123', category='hacked_subtitle_ltx')
    assert _build_context({'name': 'x'}, outcome)['javdb_category'] == 'hacked_subtitle'


def test_ordinary_size_upgrade_still_queues_deletion():
    plan = _plan(OLD.replace('btih:1', 'btih:3'), '20GB')
    assert plan.dedup_records
