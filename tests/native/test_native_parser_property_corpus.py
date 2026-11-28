"""ADR-059 native-only no-panic and public-shape properties."""

import itertools
import os

from hypothesis import Phase, given, settings
from hypothesis import strategies as st
import pytest

from parser_corpus import REPRESENTATIVE_HTML, boundary_html, draw_family, exercise


pytestmark = pytest.mark.native_property
PROFILE = os.environ.get("NATIVE_PARSER_CORPUS_PROFILE", "pr")
EXAMPLE_COUNTS = {"pr": 500, "scheduled": 5000}
FAMILIES = (
    "unicode-boundaries",
    "ascii-controls",
    "truncated-html",
    "encoded-attributes",
    "missing-nodes",
    "duplicate-nodes",
)


@pytest.mark.parametrize(
    ("entrypoint", "boundary"),
    [
        ("detect_page_type", 3000),
        ("detect_page_type", 50000),
        ("parse_tag_page", 3000),
        ("parse_tag_page", 5000),
    ],
)
def test_b05_regressions_cross_byte_boundaries(
    native_rust_core, entrypoint, boundary
):
    exercise(
        native_rust_core,
        boundary_html(boundary, "中", "across"),
        f"b05-{entrypoint}-{boundary}",
        (entrypoint,),
    )


def test_all_native_entrypoints_expose_public_shapes(native_rust_core):
    exercise(native_rust_core, REPRESENTATIVE_HTML, "public-shape")


@pytest.mark.parametrize(
    ("boundary", "marker", "placement"),
    itertools.product(
        (3000, 5000, 50000),
        ("é", "中", chr(0x1F600)),
        ("before", "across", "after"),
    ),
)
def test_unicode_width_placement_boundary_matrix(
    native_rust_core, boundary, marker, placement
):
    exercise(
        native_rust_core,
        boundary_html(boundary, marker, placement),
        f"unicode-{len(marker.encode('utf-8'))}-{placement}-{boundary}",
    )


@pytest.mark.parametrize("family", FAMILIES)
@settings(
    max_examples=EXAMPLE_COUNTS[PROFILE],
    deadline=None,
    database=None,
    phases=(Phase.explicit, Phase.generate, Phase.shrink),
    report_multiple_bugs=False,
    print_blob=True,
)
@given(data=st.data())
def test_generated_valid_unicode_and_html_families(
    native_rust_core, family, data
):
    exercise(native_rust_core, draw_family(data, family), family)
