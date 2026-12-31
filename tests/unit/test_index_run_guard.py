"""BFR-052: the daily index guard in run_service fails a broken index scan."""

import logging

import pytest

from javdb.spider.app.run_service import _index_failure_reason, _report_index_guard


def _healthy(**overrides):
    result = {
        'page_scan_stop_reason': 'exhausted',
        'unread_pages': 0,
        'page1_cards': 40,
        'page1_fresh': 40,
        'page1_fresh_unlabeled': 0,
    }
    result.update(overrides)
    return result


def _reason(idx_result, parse_all=False):
    return _index_failure_reason(idx_result, parse_all=parse_all)


class TestIndexFailureReason:
    def test_healthy_daily_scan_passes(self):
        assert _reason(_healthy()) is None

    def test_quiet_day_passes(self):
        # Few fresh pages past page 1 and nothing selected is a quiet day, not
        # a failure: only page 1 and unread pages matter.
        assert _reason(_healthy(page_scan_stop_reason='floor', page1_fresh=25)) is None

    @pytest.mark.parametrize('overrides', [
        {'unread_pages': 1},
        {'page_scan_stop_reason': 'unreadable'},
        {'page_scan_stop_reason': 'proxies-exhausted'},
        # An unreadable page 1 reads 0/0 but must name the real cause.
        {'unread_pages': 1, 'page1_cards': 0, 'page1_fresh': 0},
    ])
    def test_unread_pages_fail(self, overrides):
        assert _reason(_healthy(**overrides)) == 'index_pages_unread'

    def test_end_of_content_fails_a_daily_scan(self):
        # A 0-item movie-list or empty marker on page 4 must not end the day.
        assert _reason(_healthy(page_scan_stop_reason='end-of-content')) == 'index_end_of_content'

    @pytest.mark.parametrize('cards', [0, 40])
    def test_page1_without_fresh_badges_fails(self, cards):
        assert _reason(_healthy(page1_cards=cards, page1_fresh=0)) == 'index_page1_not_fresh'

    def test_fewer_than_half_fresh_only_warns(self):
        assert _reason(_healthy(page1_fresh=8)) is None

    def test_quarter_of_fresh_cards_without_magnet_label_fails(self):
        assert _reason(_healthy(page1_fresh_unlabeled=10)) == 'index_page1_magnet_labels_missing'

    def test_a_few_fresh_cards_without_magnet_label_pass(self):
        assert _reason(_healthy(page1_fresh_unlabeled=9)) is None

    @pytest.mark.parametrize('fresh, unlabeled', [(2, 1), (4, 2)])
    def test_one_or_two_unlabeled_cards_on_a_low_fresh_day_pass(self, fresh, unlabeled):
        assert _reason(_healthy(page1_fresh=fresh, page1_fresh_unlabeled=unlabeled)) is None

    def test_three_unlabeled_of_few_fresh_cards_fail(self):
        assert _reason(
            _healthy(page1_fresh=4, page1_fresh_unlabeled=3),
        ) == 'index_page1_magnet_labels_missing'

    def test_parse_all_may_end_on_empty_or_unread_pages(self):
        assert _reason(
            _healthy(unread_pages=3, page_scan_stop_reason='end-of-content'),
            parse_all=True,
        ) is None

    def test_parse_all_fails_on_an_unread_page_before_a_readable_one(self):
        # Page 2 unread, page 3 readable: the sweep skipped page 2's movies.
        assert _reason(
            _healthy(unread_pages=1, unread_pages_before_last_valid=1,
                     page_scan_stop_reason='end-of-content'),
            parse_all=True,
        ) == 'index_pages_unread'

    def test_parse_all_still_checks_page1(self):
        assert _reason(_healthy(page1_fresh=0), parse_all=True) == 'index_page1_not_fresh'

    def test_unmeasured_keys_skip_the_checks(self):
        # href-file, an empty range or a scan not starting at page 1.
        assert _reason({'page_scan_stop_reason': None}) is None
        assert _reason({'page_scan_stop_reason': 'exhausted', 'unread_pages': 0}) is None


class TestReportIndexGuard:
    def test_failure_exits_1(self):
        with pytest.raises(SystemExit) as exc_info:
            _report_index_guard(_healthy(page1_fresh=0), 'index_page1_not_fresh')
        assert exc_info.value.code == 1

    def test_stale_page1_warns_in_log_and_step_summary(self, tmp_path, monkeypatch, caplog):
        summary = tmp_path / 'summary.md'
        monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
        caplog.set_level(logging.WARNING)

        _report_index_guard(_healthy(page1_fresh=8), None)

        assert 'Index guard warning: only 8 of 40 page-1 cards' in caplog.text
        assert 'only 8 of 40 page-1 cards' in summary.read_text(encoding='utf-8')

    def test_fresh_page1_does_not_warn(self, tmp_path, monkeypatch, caplog):
        summary = tmp_path / 'summary.md'
        monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
        caplog.set_level(logging.WARNING)

        _report_index_guard(_healthy(page1_fresh=20), None)

        assert 'Index guard warning' not in caplog.text
        assert not summary.exists()


def test_adhoc_run_fails_only_when_no_index_page_was_read():
    """BFR-055: a dead listing URL bans no proxy, so the guard must fail the run."""
    def reason(**idx):
        return _index_failure_reason(idx, parse_all=False, adhoc=True)

    assert reason(unread_pages=3, last_valid_page=0) == 'index_pages_unread'
    assert reason(unread_pages=2, last_valid_page=1, page1_fresh=0) is None
    assert reason(unread_pages=0, last_valid_page=0) is None
    # Page 1 unread, page 2 the listing's valid empty end: the site did answer.
    assert reason(unread_pages=1, last_valid_page=0,
                  page_scan_stop_reason='end-of-content') is None
