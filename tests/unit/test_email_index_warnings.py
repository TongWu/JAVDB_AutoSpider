"""BFR-052: the spider's page-1 freshness warning reaches the email report."""

from javdb.integrations.notify.email.log_analysis import (
    extract_index_warnings,
    extract_spider_statistics,
)
from javdb.integrations.notify.email.report_builder import format_email_report

_WARNING = "only 8 of 40 page-1 cards carry a today/yesterday badge - possible badge drift"


def test_extract_index_warnings_reads_the_spider_log(tmp_path):
    log = tmp_path / "spider.log"
    log.write_text(
        "20:03:51  IndexFetch  [Page  1] Found 1 entries\n"
        f"20:03:52 ⚠ RunService  Index guard warning: {_WARNING}\n",
        encoding="utf-8",
    )
    assert extract_index_warnings(str(log)) == [_WARNING]
    assert extract_index_warnings(str(tmp_path / "missing.log")) == []


def test_email_spider_section_shows_index_warnings(tmp_path):
    stats = extract_spider_statistics(str(tmp_path / "missing.log"))
    stats["index_warnings"] = [_WARNING]

    body = format_email_report(stats, None, None, None, show_uploader=False, show_pikpak=False)

    assert f"⚠ {_WARNING}" in body


def test_email_without_index_warnings_has_no_warning_line(tmp_path):
    stats = extract_spider_statistics(str(tmp_path / "missing.log"))

    body = format_email_report(stats, None, None, None, show_uploader=False, show_pikpak=False)

    assert "page-1 cards" not in body
