"""Unit tests for the raw new-release counter used by dynamic pagination.

ADR-057 D1: the page-scan policy must steer on the site's own today/yesterday
badges, not on how many entries survive the phase gates — a page can be 100%
fresh and still select nothing.
"""

import pytest

from javdb.parsing import parse_index_page
from javdb.parsing.models import IndexPageResult, MovieIndexEntry
from javdb.pipeline.index_selection import (
    _is_today_release,
    _is_yesterday_release,
    count_new_release_entries,
    page1_health,
    select_index_entries,
)


def _page(*tag_lists, has_movie_list=True):
    return IndexPageResult(
        has_movie_list=has_movie_list,
        movies=[
            MovieIndexEntry(href=f'/v/x{i}', video_code=f'ABC-{i}', tags=list(tags))
            for i, tags in enumerate(tag_lists)
        ],
    )


def test_counts_traditional_chinese_badges():
    page = _page(['含中字磁鏈', '今日新種'], ['含磁鏈', '昨日新種'], ['含磁鏈'])
    assert count_new_release_entries(page) == 2


def test_counts_simplified_and_english_badges():
    page = _page(['今日新种'], ['Yesterday'], ['Today'], ['DL'])
    assert count_new_release_entries(page) == 3


def test_magnet_only_page_is_not_fresh():
    assert count_new_release_entries(_page(['含磁鏈'], ['CnSub DL'], ['無磁鏈'])) == 0


def test_entry_without_video_code_still_counts():
    # Selection skips code-less entries; the freshness signal must not, or a
    # page of unparsed codes would read as the end of the fresh block.
    page = IndexPageResult(
        has_movie_list=True,
        movies=[MovieIndexEntry(href='/v/x', video_code='', tags=['今日新種'])],
    )
    assert count_new_release_entries(page) == 1


def test_page_without_movie_list_is_zero():
    assert count_new_release_entries(_page(['今日新種'], has_movie_list=False)) == 0


def test_none_page_is_zero():
    assert count_new_release_entries(None) == 0


# --- first-magnet badges (今日首種 / 昨日首種) ---------------------------------
#
# JavDB split its freshness badge: 新種 = an existing movie gained a magnet,
# 首種 = the movie's first-ever magnet. They never share a card, so a page of
# first-magnet movies read as "not fresh" until 首種 joined the badge sets.

_TODAY_FIRST = ['今日首種', '今日首种', '1st Today']
_YESTERDAY_FIRST = ['昨日首種', '昨日首种', '1st Yest.']


@pytest.mark.parametrize('badge', _TODAY_FIRST + _YESTERDAY_FIRST)
def test_first_magnet_badges_count_as_fresh(badge):
    assert count_new_release_entries(_page(['含磁鏈', badge], ['含磁鏈'])) == 1


@pytest.mark.parametrize('badge', _TODAY_FIRST)
def test_first_magnet_today_badge_is_today_not_yesterday(badge):
    assert _is_today_release([badge])
    assert not _is_yesterday_release([badge])


@pytest.mark.parametrize('badge', _YESTERDAY_FIRST)
def test_first_magnet_yesterday_badge_is_yesterday_not_today(badge):
    assert _is_yesterday_release([badge])
    assert not _is_today_release([badge])


def test_new_comment_badge_is_not_a_magnet_freshness_signal():
    # 今日新評 = "new comment today"; it says nothing about magnets.
    assert count_new_release_entries(_page(['含磁鏈', '今日新評'])) == 0


# Card markup copied from live javdb.com (zh-TW, 2026-10): the badges carry
# extra classes (`is-first-torrent`, `is-light`) and a title attribute.
_LIVE_INDEX_HTML = """
<div class="movie-list h cols-4 vcols-8">
  <div class="item"><a href="/v/OXqvev" class="box" title="t1">
    <div class="video-title"><strong>VRPRD-204</strong> t1</div>
    <div class="score"><span class="value">4.0分, 由14人評價</span></div>
    <div class="meta">2026-09-02</div>
    <div class="tags has-addons">
      <span class="tag is-warning">含中字磁鏈</span>
      <span class="tag is-first-torrent" title="本片此前無資源，今天首次有磁鏈">今日首種</span>
    </div></a></div>
  <div class="item"><a href="/v/AaBbCc" class="box" title="t2">
    <div class="video-title"><strong>AGMX-271</strong> t2</div>
    <div class="score"><span class="value">4.0分, 由14人評價</span></div>
    <div class="meta">2026-08-25</div>
    <div class="tags has-addons">
      <span class="tag is-warning">含中字磁鏈</span>
      <span class="tag is-first-torrent is-light" title="本片此前無資源，昨天首次有磁鏈">昨日首種</span>
    </div></a></div>
  <div class="item"><a href="/v/DdEeFf" class="box" title="t3">
    <div class="video-title"><strong>OLD-001</strong> t3</div>
    <div class="score"><span class="value">4.0分, 由14人評價</span></div>
    <div class="meta">2020-01-01</div>
    <div class="tags has-addons">
      <span class="tag is-warning">含中字磁鏈</span>
    </div></a></div>
</div>
"""


def test_first_magnet_cards_flow_through_phase1_selection():
    page = parse_index_page(_LIVE_INDEX_HTML, page_num=1)

    assert count_new_release_entries(page) == 2

    selected = select_index_entries(page, page_num=1, phase=1)
    by_code = {e['video_code']: e for e in selected}

    assert set(by_code) == {'VRPRD-204', 'AGMX-271'}
    assert by_code['VRPRD-204']['is_today_release'] is True
    assert by_code['VRPRD-204']['is_yesterday_release'] is False
    assert by_code['AGMX-271']['is_today_release'] is False
    assert by_code['AGMX-271']['is_yesterday_release'] is True


# --- LTX labels (2026-12-28) ---------------------------------------------------
#
# An LTX card carries 含LTX磁鏈 instead of 含磁鏈 / 含中字磁鏈, and shows its
# subtitle as a separate 字幕 badge. Markup copied from live javdb.com.
_LTX_CARD = """
  <div class="item"><a href="/v/{code}" class="box" title="t">
    <div class="video-title"><strong>{code}</strong> t</div>
    <div class="score"><span class="value">4.5分, 由200人評價</span></div>
    <div class="meta">2026-12-20</div>
    <div class="tags has-addons">
      <span class="tag is-crack-magnet">{magnet}</span>
      {subtitle}
      <span class="tag is-info" title="本片今天新增了磁鏈">{badge}</span>
    </div></a></div>
"""


@pytest.mark.parametrize('magnet, subtitle, badge', [
    ('含LTX磁鏈', '字幕', '今日新種'),
    ('LTX DL', 'SUB', 'Today'),
])
@pytest.mark.parametrize('is_adhoc_mode', [False, True])
def test_ltx_cards_are_labelled_and_split_by_subtitle(magnet, subtitle, badge, is_adhoc_mode):
    page = parse_index_page(
        '<div class="movie-list h cols-4 vcols-8">'
        + _LTX_CARD.format(code='SUB-001', magnet=magnet, badge=badge,
                           subtitle=f'<span class="tag is-warning">{subtitle}</span>')
        + _LTX_CARD.format(code='RAW-002', magnet=magnet, badge=badge, subtitle='')
        + '</div>',
        page_num=1,
    )

    assert page1_health(page) == {
        'page1_cards': 2, 'page1_fresh': 2, 'page1_fresh_unlabeled': 0,
    }
    codes = {
        phase: [e['video_code'] for e in select_index_entries(
            page, page_num=1, phase=phase, is_adhoc_mode=is_adhoc_mode)]
        for phase in (1, 2)
    }
    assert codes == {1: ['SUB-001'], 2: ['RAW-002']}
