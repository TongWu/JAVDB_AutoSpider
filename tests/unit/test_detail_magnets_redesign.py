"""Detail-page magnets on JavDB's 2026-11 markup (``<div class="item " data-files=...>``).

Before the fix both parsers matched only ``item columns is-desktop`` and returned
zero magnets, so every movie logged "No suitable magnet found".
"""
import os
import re

import pytest

FIXTURE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "fixtures", "parser", "detail_magnets_redesign_2026_11.html",
)


def _html():
    with open(FIXTURE, encoding="utf-8") as f:
        return f.read()


def _parsers():
    from javdb.parsing.fallback.detail_parser import parse_detail_page as py_parse
    yield pytest.param(py_parse, id="python")
    try:
        from javdb.rust_core import parse_detail_page as rust_parse
    except ImportError:
        return
    yield pytest.param(rust_parse, id="rust")


@pytest.mark.parametrize("parse", list(_parsers()))
def test_ed2k_rows_are_not_magnets(parse):
    # qBittorrent rejects ed2k:// (HTTP 409); a 13.85GB ed2k row would
    # otherwise win the size ranking and replace a real magnet.
    assert all(m.href.startswith("magnet:") for m in parse(_html()).magnets)


@pytest.mark.parametrize("parse", list(_parsers()))
def test_ed2k_rows_are_kept_apart(parse):
    detail = parse(_html())
    assert [(e.name, e.size, e.file_count, e.timestamp, e.tags) for e in detail.ed2k_links] == [
        ("ABC-123-LTX-4K60fps.mp4", "13.85GB", 1, "2026-11-20", ["ED2K", "高清"]),
    ]
    assert detail.ed2k_links[0].href.startswith("ed2k://|file|ABC-123-LTX-4K60fps.mp4|")
    assert detail.to_dict()["ed2k_links"][0]["href"] == detail.ed2k_links[0].href


@pytest.mark.parametrize("parse", list(_parsers()))
def test_ed2k_row_without_its_link_is_dropped(parse):
    # Anonymous visitors get href="/login" in place of the ed2k link.
    html = re.sub(r'href="ed2k://[^"]*"', 'href="/login"', _html())
    detail = parse(html)
    assert detail.ed2k_links == []
    assert len(detail.magnets) == 2


@pytest.mark.parametrize("parse", list(_parsers()))
def test_redesigned_magnet_items_are_parsed(parse):
    detail = parse(_html())
    magnets = detail.magnets
    assert [m.name for m in magnets] == ["ABC-123-C.torrent", "ABC-123-UC.无码破解.torrent"]
    assert [m.size for m in magnets] == ["5.55GB", "9.69GB"]
    # File count now comes from data-files (meta text only has the size).
    assert [m.file_count for m in magnets] == [0, 5]
    assert magnets[0].tags == ["高清", "字幕"]
    assert magnets[1].timestamp == "2026-02-25"


def test_redesigned_page_yields_categorised_magnets():
    from javdb.parsing import parse_detail_page
    from javdb.parsing.magnet_categorize import categorize

    detail = parse_detail_page(_html())
    result = categorize(detail.get_magnets_as_legacy())
    assert result["no_subtitle"] == ""  # the only no-subtitle row is ed2k
    assert result["subtitle"].startswith("magnet:?xt=urn:btih:aaaa")
    assert result["hacked_subtitle"].startswith("magnet:?xt=urn:btih:bbbb")
