"""Shared generation, shape, failure-retention, and replay helpers for ADR-059."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
from typing import Iterable

from hypothesis import strategies as st


ENTRYPOINTS = (
    "detect_page_type",
    "parse_index_page",
    "parse_detail_page",
    "parse_category_page",
    "parse_top_page",
    "parse_tag_page",
)
INPUT_HASH = hashlib.sha256()
CALLS: Counter[str] = Counter()
FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "parser"
REPRESENTATIVE_HTML = "\n".join(
    (FIXTURE_ROOT / name).read_text(encoding="utf-8")
    for name in (
        "index_edge_cases.html",
        "detail_actor_edge_cases.html",
        "category_actor_edge_cases.html",
        "top_edge_cases.html",
        "tag_edge_cases.html",
    )
)
TRUNCATION_FRAGMENTS = tuple(
    (FIXTURE_ROOT / name).read_text(encoding="utf-8")
    for name in (
        "index_edge_cases.html",
        "detail_actor_edge_cases.html",
        "category_actor_edge_cases.html",
        "top_edge_cases.html",
        "tag_edge_cases.html",
    )
)
NODE_FRAGMENTS = {
    "movie": (
        '<div class="movie-list"><a class="box" href="/v/ABC-001">'
        '<div class="video-title"><strong>ABC-001</strong> title</div></a></div>'
    ),
    "metadata": (
        '<div class="video-meta-panel"><div class="panel-block">'
        '<strong>番号:</strong><span class="value">ABC-001</span></div></div>'
    ),
    "tag": (
        '<div id="tags"><dt class="tag-category" data-cid="1">'
        '<strong>Genre</strong><span class="tag-items">'
        '<a href="?c1=2">Drama</a></span></dt></div>'
    ),
    "actor": (
        '<div class="video-meta-panel"><div class="panel-block">'
        '<strong>演員:</strong><span class="value">'
        '<a href="/actors/example">Actor ♀</a></span></div></div>'
    ),
    "magnet": (
        '<div id="magnets-content"><div class="item">'
        '<a href="magnet:?xt=urn:btih:0123456789abcdef">file</a></div></div>'
    ),
}


def boundary_html(boundary: int, marker: str, placement: str) -> str:
    """Place one UTF-8 marker immediately before, across, or after a byte boundary."""
    width = len(marker.encode("utf-8"))
    if width not in (1, 2, 3, 4):
        raise ValueError("marker must encode to one through four UTF-8 bytes")
    starts = {
        "before": boundary - width,
        "across": boundary - width + 1,
        "after": boundary,
    }
    try:
        prefix_bytes = starts[placement]
    except KeyError as error:
        raise ValueError(f"unknown placement: {placement}") from error
    if prefix_bytes < 0:
        raise ValueError("boundary is too small for marker")
    return "A" * prefix_bytes + marker + '<div class="movie-list"></div>'


def draw_family(data: object, family: str) -> str:
    """Draw one credential-free valid-Unicode input from a named family."""
    if family == "unicode-boundaries":
        boundary = data.draw(st.sampled_from((3000, 5000, 50000)), label="boundary")
        marker = data.draw(
            st.sampled_from(("é", "Ω", "中", "€", chr(0x1F600), chr(0x10348))),
            label="unicode-marker",
        )
        placement = data.draw(
            st.sampled_from(("before", "across", "after")), label="placement"
        )
        tail = data.draw(
            st.text(st.characters(exclude_categories=("Cs",)), max_size=24),
            label="unicode-tail",
        )
        return boundary_html(boundary, marker, placement) + tail

    if family == "ascii-controls":
        boundary = data.draw(st.sampled_from((3000, 5000, 50000)), label="boundary")
        marker = data.draw(st.sampled_from(("A", "Z", "0")), label="ascii-marker")
        placement = data.draw(
            st.sampled_from(("before", "across", "after")), label="placement"
        )
        return boundary_html(boundary, marker, placement)

    if family == "truncated-html":
        fragment = data.draw(st.sampled_from(TRUNCATION_FRAGMENTS), label="fragment")
        end = data.draw(st.integers(min_value=0, max_value=len(fragment)), label="end")
        return fragment[:end]

    if family == "encoded-attributes":
        encoded = data.draw(
            st.sampled_from(("%E4%B8%AD", "%F0%9F%98%80", "%2Factors%2FABC", "%26")),
            label="percent-encoded",
        )
        entity = data.draw(
            st.sampled_from(("&amp;", "&#20013;", "&#x1F600;", "&quot;")),
            label="html-entity",
        )
        return (
            '<html><head><meta property="og:url" content="https://javdb.com/tags?c1='
            + encoded
            + '"></head><body><div class="movie-list"><a class="box" href="/v/'
            + encoded
            + '"><div class="video-title"><strong>ABC-001</strong>'
            + entity
            + "</div></a></div></body></html>"
        )

    if family == "missing-nodes":
        present = data.draw(
            st.sets(st.sampled_from(tuple(NODE_FRAGMENTS)), max_size=len(NODE_FRAGMENTS)),
            label="present-nodes",
        )
        return "<html><body>" + "".join(
            NODE_FRAGMENTS[name] for name in NODE_FRAGMENTS if name in present
        ) + "</body></html>"

    if family == "duplicate-nodes":
        node = data.draw(st.sampled_from(tuple(NODE_FRAGMENTS)), label="node")
        count = data.draw(st.integers(min_value=2, max_value=5), label="count")
        return "<html><body>" + NODE_FRAGMENTS[node] * count + "</body></html>"

    raise ValueError(f"unknown family: {family}")


def _failure_path() -> Path:
    root = Path(os.environ.get("NATIVE_PARSER_ARTIFACT_DIR", ".native-parser"))
    root.mkdir(parents=True, exist_ok=True)
    return root / "failing-input.json"


def _retain_failure(entrypoint: str, html: str, family: str) -> None:
    payload = {"entrypoint": entrypoint, "family": family, "html": html}
    _failure_path().write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _record(entrypoint: str, html: str, family: str) -> None:
    encoded = json.dumps(
        {"entrypoint": entrypoint, "family": family, "html": html},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    INPUT_HASH.update(len(encoded).to_bytes(8, "big"))
    INPUT_HASH.update(encoded)
    CALLS[entrypoint] += 1


def assert_public_shape(name: str, result: object) -> None:
    if name == "detect_page_type":
        assert isinstance(result, str)
        return

    if name == "parse_detail_page":
        _assert_detail_shape(result)
        return

    assert isinstance(result.has_movie_list, bool)
    assert isinstance(result.movies, list)
    assert isinstance(result.page_title, str)
    for movie in result.movies:
        _assert_movie_shape(movie)

    if name == "parse_category_page":
        assert isinstance(result.category_type, str)
        assert isinstance(result.category_name, str)
    elif name == "parse_top_page":
        assert isinstance(result.top_type, str)
        assert result.period is None or isinstance(result.period, str)
    elif name == "parse_tag_page":
        assert isinstance(result.categories, list)
        assert isinstance(result.current_selections, dict)
        assert all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in result.current_selections.items()
        )
        for category in result.categories:
            assert isinstance(category.category_id, str)
            assert isinstance(category.name, str)
            assert isinstance(category.options, list)
            assert isinstance(category.get_id_to_name_map(), dict)
            assert isinstance(category.get_name_to_id_map(), dict)
            assert isinstance(category.get_selected(), list)
            for option in category.options:
                assert isinstance(option.name, str)
                assert isinstance(option.tag_id, str)
                assert isinstance(option.selected, bool)
        assert callable(result.get_category_by_id)
        assert callable(result.get_category_by_name)
        assert isinstance(result.get_full_id_to_name_map(), dict)


def _assert_movie_shape(movie: object) -> None:
    for attribute in (
        "href",
        "video_code",
        "video_code_family",
        "title",
        "rate",
        "comment_count",
        "release_date",
        "cover_url",
    ):
        assert isinstance(getattr(movie, attribute), str)
    assert isinstance(movie.tags, list)
    assert all(isinstance(tag, str) for tag in movie.tags)
    assert isinstance(movie.page, int)
    assert movie.ranking is None or isinstance(movie.ranking, int)


def _assert_link_shape(link: object) -> None:
    assert isinstance(link.name, str)
    assert isinstance(link.href, str)


def _assert_detail_shape(detail: object) -> None:
    for attribute in (
        "title",
        "video_code",
        "code_prefix_link",
        "duration",
        "release_date",
        "rate",
        "comment_count",
        "poster_url",
    ):
        assert isinstance(getattr(detail, attribute), str)
    for attribute in ("publisher", "maker", "series"):
        link = getattr(detail, attribute)
        if link is not None:
            _assert_link_shape(link)
    for attribute in ("directors", "tags"):
        links = getattr(detail, attribute)
        assert isinstance(links, list)
        for link in links:
            _assert_link_shape(link)
    assert isinstance(detail.fanart_urls, list)
    assert all(isinstance(url, str) for url in detail.fanart_urls)
    assert detail.trailer_url is None or isinstance(detail.trailer_url, str)
    assert isinstance(detail.actors, list)
    for actor in detail.actors:
        _assert_link_shape(actor)
        assert isinstance(actor.gender, str)
    assert isinstance(detail.no_actor_listing, bool)
    assert isinstance(detail.magnets, list)
    for magnet in detail.magnets:
        assert isinstance(magnet.href, str)
        assert isinstance(magnet.name, str)
        assert isinstance(magnet.tags, list)
        assert all(isinstance(tag, str) for tag in magnet.tags)
        assert isinstance(magnet.size, str)
        assert isinstance(magnet.file_count, int)
        assert isinstance(magnet.timestamp, str)
    for attribute in ("review_count", "want_count", "watched_count"):
        assert isinstance(getattr(detail, attribute), int)
    assert isinstance(detail.parse_success, bool)
    assert isinstance(detail.get_first_actor_name(), str)
    assert isinstance(detail.get_first_actor_gender(), str)
    assert isinstance(detail.get_first_actor_href(), str)
    assert isinstance(detail.get_supporting_actors_json(), str)
    legacy = detail.get_magnets_as_legacy()
    assert isinstance(legacy, list)
    assert all(isinstance(item, dict) for item in legacy)


def exercise(
    native: object,
    html: str,
    family: str,
    entrypoints: Iterable[str] = ENTRYPOINTS,
) -> None:
    """Invoke selected native entrypoints, retaining the exact input on failure."""
    for name in entrypoints:
        _record(name, html, family)
        try:
            result = getattr(native, name)(html)
            assert_public_shape(name, result)
        except BaseException as error:
            is_panic = (
                type(error).__name__ == "PanicException"
                and type(error).__module__ == "pyo3_runtime"
            )
            if is_panic or isinstance(error, Exception):
                _retain_failure(name, html, family)
            if is_panic:
                raise AssertionError(f"native panic in {name}: {error}") from error
            raise
