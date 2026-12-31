"""
Unit tests for email_notification.py functions (formerly in pipeline.py).
"""
import os
import sys
import pytest
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

# Add project root to path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, project_root)

# Import functions from the notify email package, by responsibility (ADR-015 Phase 6).
import javdb.integrations.notify.email.log_analysis as email_notification
from javdb.integrations.notify.email.log_analysis import (
    analyze_spider_log,
    analyze_uploader_log,
    analyze_pikpak_log,
    analyze_pipeline_log,
    extract_dedup_statistics,
    extract_spider_statistics,
    extract_uploader_statistics,
    extract_pikpak_statistics,
    _extract_last_dedup_executor_run,
)
from javdb.integrations.notify.email.report_builder import (
    format_email_report,
    get_report_display_datetime,
)

# Import mask_sensitive_info from git_helper (it's now the canonical location)
from javdb.infra.git_helper import mask_sensitive_info


def get_log_summary(log_path, lines=200):
    """Helper function to get last N lines from a log file."""
    if not os.path.exists(log_path):
        return f'Log file not found: {log_path}'
    with open(log_path, 'r', encoding='utf-8') as f:
        log_lines = f.readlines()
    return ''.join(log_lines[-lines:])


class TestMaskSensitiveInfo:
    """Test cases for mask_sensitive_info function."""
    
    def test_mask_github_token(self):
        """Test masking GitHub personal access token."""
        text = "Using token: ghp_1234567890abcdefghijklmnopqrstuvwxyz"
        result = mask_sensitive_info(text)
        assert 'ghp_***MASKED***' in result
        assert 'ghp_1234567890' not in result
    
    def test_mask_other_github_tokens(self):
        """Test masking other GitHub token types."""
        text = "Token gho_1234567890abcdefghijklmnopqrstuvwxyz"
        result = mask_sensitive_info(text)
        assert 'gh*_***MASKED***' in result
    
    def test_mask_password_in_config(self):
        """Test masking password in configuration."""
        text = "password: mysecretpassword123"
        result = mask_sensitive_info(text)
        assert 'mysecretpassword123' not in result
        assert '***MASKED***' in result
    
    def test_mask_smtp_password(self):
        """Test masking SMTP password."""
        text = "SMTP_PASSWORD: mysmtppassword"
        result = mask_sensitive_info(text)
        assert 'mysmtppassword' not in result
        assert '***MASKED***' in result
    
    def test_empty_text(self):
        """Test with empty text."""
        assert mask_sensitive_info('') == ''
        assert mask_sensitive_info(None) is None
    
    def test_normal_text_unchanged(self):
        """Test that normal text is not modified."""
        text = "This is a normal log message without any secrets"
        result = mask_sensitive_info(text)
        assert result == text


class TestGetLogSummary:
    """Test cases for get_log_summary function."""
    
    def test_log_file_not_found(self, temp_dir):
        """Test with non-existent log file."""
        log_path = os.path.join(temp_dir, 'nonexistent.log')
        result = get_log_summary(log_path)
        assert 'Log file not found' in result
    
    def test_log_summary_extraction(self, temp_dir):
        """Test extracting last N lines from log."""
        log_path = os.path.join(temp_dir, 'test.log')
        with open(log_path, 'w') as f:
            for i in range(300):
                f.write(f"Log line {i}\n")
        
        result = get_log_summary(log_path, lines=50)
        lines = result.strip().split('\n')
        assert len(lines) == 50
        assert 'Log line 299' in result
        assert 'Log line 250' in result


class TestAnalyzeSpiderLog:
    """Test cases for analyze_spider_log function."""
    
    def test_log_not_found(self, temp_dir):
        """Test with non-existent log file - not critical since script may not have run."""
        log_path = os.path.join(temp_dir, 'nonexistent.log')
        is_critical, error_msg, log_exists = analyze_spider_log(log_path)
        # Missing log is not critical - email notification should still succeed
        assert is_critical is False
        assert 'not found' in error_msg
        assert log_exists is False
    
    def test_proxy_ban_detected(self, temp_dir):
        """Test detection of proxy ban in log."""
        log_path = os.path.join(temp_dir, 'spider.log')
        with open(log_path, 'w') as f:
            f.write("CRITICAL: PROXY BAN DETECTED DURING THIS RUN\n")
        
        is_critical, error_msg, log_exists = analyze_spider_log(log_path)
        assert is_critical is True
        assert 'Proxy ban' in error_msg
        assert log_exists is True
    
    def test_successful_run(self, temp_dir):
        """Test successful spider run detection."""
        log_path = os.path.join(temp_dir, 'spider.log')
        with open(log_path, 'w') as f:
            f.write("PHASE 1: Processing entries\n")
            f.write("Successfully fetched URL: https://javdb.com/?page=1\n")
            f.write("Total entries found: 50\n")
            f.write("OVERALL SUMMARY\n")
        
        is_critical, error_msg, log_exists = analyze_spider_log(log_path)
        assert is_critical is False
        assert error_msg is None
        assert log_exists is True


class TestAnalyzeUploaderLog:
    """Test cases for analyze_uploader_log function."""
    
    def test_log_not_found(self, temp_dir):
        """Test with non-existent log file - not critical since script may not have run."""
        log_path = os.path.join(temp_dir, 'nonexistent.log')
        is_critical, error_msg, log_exists = analyze_uploader_log(log_path)
        # Missing log is not critical - email notification should still succeed
        assert is_critical is False
        assert 'not found' in error_msg
        assert log_exists is False
    
    def test_qbittorrent_connection_failure(self, temp_dir):
        """Test detection of qBittorrent connection failure."""
        log_path = os.path.join(temp_dir, 'uploader.log')
        with open(log_path, 'w') as f:
            f.write("Cannot connect to qBittorrent\n")
        
        is_critical, error_msg, log_exists = analyze_uploader_log(log_path)
        assert is_critical is True
        assert 'qBittorrent' in error_msg
        assert log_exists is True
    
    def test_successful_upload(self, temp_dir):
        """Test successful upload detection."""
        log_path = os.path.join(temp_dir, 'uploader.log')
        with open(log_path, 'w') as f:
            f.write("Starting to add torrents\n")
            f.write("Successfully added: 10\n")
            f.write("Failed to add: 0\n")
        
        is_critical, error_msg, log_exists = analyze_uploader_log(log_path)
        assert is_critical is False
        assert log_exists is True


class TestAnalyzePikpakLog:
    """Test cases for analyze_pikpak_log function."""
    
    def test_log_not_found(self, temp_dir):
        """Test with non-existent log file - should not be critical."""
        log_path = os.path.join(temp_dir, 'nonexistent.log')
        is_critical, error_msg, log_exists = analyze_pikpak_log(log_path)
        # PikPak is optional, so missing log is not critical
        assert is_critical is False
        assert log_exists is False
    
    def test_qbittorrent_login_failure(self, temp_dir):
        """Test detection of qBittorrent login failure in PikPak."""
        log_path = os.path.join(temp_dir, 'pikpak.log')
        with open(log_path, 'w') as f:
            f.write("qBittorrent login failed\n")
        
        is_critical, error_msg, log_exists = analyze_pikpak_log(log_path)
        assert is_critical is True
        assert 'qBittorrent' in error_msg
        assert log_exists is True

    def test_adhoc_failure_is_not_critical(self, temp_dir):
        """Adhoc qB is optional: its connection failure (bridge logs WARNING and
        continues on primary, exit 0) must NOT mark the pipeline as failed even
        though the line carries 'Failed to login qBittorrent' / 'Connection refused'."""
        log_path = os.path.join(temp_dir, 'pikpak.log')
        with open(log_path, 'w') as f:
            f.write("Found 122 torrents across categories (primary QB)\n")
            f.write(
                "Failed to connect to adhoc qBittorrent: Failed to login qBittorrent: "
                "HTTPConnectionPool(host='65.0.0.1', port=1230): Max retries exceeded "
                "(Caused by NewConnectionError('Connection refused'))\n"
            )
            f.write("Continuing with primary QB only\n")
            f.write("Batch upload completed: 1 successful, 0 failed\n")

        is_critical, error_msg, log_exists = analyze_pikpak_log(log_path)
        assert is_critical is False
        assert error_msg is None
        assert log_exists is True

    def test_primary_failure_still_critical(self, temp_dir):
        """A primary-QB outage (no 'adhoc' tag on the line) must still be critical."""
        log_path = os.path.join(temp_dir, 'pikpak.log')
        with open(log_path, 'w') as f:
            f.write("Failed to login qBittorrent at http://10.0.0.1:8080\n")

        is_critical, error_msg, log_exists = analyze_pikpak_log(log_path)
        assert is_critical is True
        assert 'qBittorrent' in error_msg
        assert log_exists is True


class TestAnalyzePipelineLog:
    """Test cases for analyze_pipeline_log function."""
    
    def test_log_not_found(self, temp_dir):
        """Test with non-existent log file - not critical since email should still work."""
        log_path = os.path.join(temp_dir, 'nonexistent.log')
        is_critical, error_msg, log_exists = analyze_pipeline_log(log_path)
        # Missing log is not critical - email notification should still succeed
        assert is_critical is False
        assert 'not found' in error_msg
        assert log_exists is False
    
    def test_script_execution_failure(self, temp_dir):
        """Test detection of script execution failure."""
        log_path = os.path.join(temp_dir, 'pipeline.log')
        with open(log_path, 'w') as f:
            f.write("PIPELINE EXECUTION ERROR\n")
            f.write("Script scripts/spider failed with return code 1\n")
        
        is_critical, error_msg, log_exists = analyze_pipeline_log(log_path)
        assert is_critical is True
        assert 'spider' in error_msg or 'Pipeline' in error_msg
        assert log_exists is True
    
    def test_syntax_error_detected(self, temp_dir):
        """Test detection of syntax errors in pipeline log."""
        log_path = os.path.join(temp_dir, 'pipeline.log')
        with open(log_path, 'w') as f:
            f.write("Starting pipeline...\n")
            f.write("IndentationError: unexpected indent\n")
        
        is_critical, error_msg, log_exists = analyze_pipeline_log(log_path)
        assert is_critical is True
        assert 'IndentationError' in error_msg
        assert log_exists is True
    
    def test_module_not_found_error(self, temp_dir):
        """Test detection of ModuleNotFoundError."""
        log_path = os.path.join(temp_dir, 'pipeline.log')
        with open(log_path, 'w') as f:
            f.write("Starting pipeline...\n")
            f.write("ModuleNotFoundError: No module named 'missing_module'\n")
        
        is_critical, error_msg, log_exists = analyze_pipeline_log(log_path)
        assert is_critical is True
        assert 'module' in error_msg.lower()
        assert log_exists is True
    
    def test_import_error_detected(self, temp_dir):
        """Test detection of ImportError."""
        log_path = os.path.join(temp_dir, 'pipeline.log')
        with open(log_path, 'w') as f:
            f.write("Starting pipeline...\n")
            f.write("ImportError: cannot import name 'something'\n")
        
        is_critical, error_msg, log_exists = analyze_pipeline_log(log_path)
        assert is_critical is True
        assert 'Import' in error_msg
        assert log_exists is True
    
    def test_successful_run(self, temp_dir):
        """Test successful pipeline run detection."""
        log_path = os.path.join(temp_dir, 'pipeline.log')
        with open(log_path, 'w') as f:
            f.write("Starting pipeline...\n")
            f.write("Step 1: Running Spider...\n")
            f.write("Spider completed successfully\n")
            f.write("Pipeline completed\n")
        
        is_critical, error_msg, log_exists = analyze_pipeline_log(log_path)
        assert is_critical is False
        assert error_msg is None
        assert log_exists is True


class TestExtractSpiderStatistics:
    """Test cases for extract_spider_statistics function."""
    
    def test_log_not_found(self, temp_dir):
        """Test with non-existent log file."""
        log_path = os.path.join(temp_dir, 'nonexistent.log')
        stats = extract_spider_statistics(log_path)
        # When log not found, discovered should be None (not 0) per new logic
        assert stats['overall']['total_discovered'] is None
    
    def test_statistics_extraction(self, temp_dir):
        """Test extracting statistics from spider log (new format with no_new_torrents)."""
        log_path = os.path.join(temp_dir, 'spider.log')
        with open(log_path, 'w') as f:
            f.write("[Page  1] Found  20 entries for phase 1,  10 for phase 2\n")
            f.write("[Page  2] Found  15 entries for phase 1,   0 for phase 2\n")
            f.write("Phase 1 completed: 35 movies discovered, 28 processed, 3 skipped (history), 1 no new torrents, 1 failed\n")
            f.write("Phase 2 completed: 10 movies discovered, 7 processed, 1 skipped (history), 0 no new torrents, 1 failed\n")
            f.write("Total movies discovered: 45\n")
            f.write("Successfully processed: 35\n")
            f.write("Skipped already parsed in previous runs: 4\n")
            f.write("No new torrents to download: 1\n")
            f.write("Failed to fetch/parse: 2\n")
        
        stats = extract_spider_statistics(log_path)
        assert stats['phase1']['discovered'] == 35
        assert stats['phase1']['processed'] == 28
        assert stats['phase1']['skipped_history'] == 3
        assert stats['phase1']['no_new_torrents'] == 1
        assert stats['phase1']['failed'] == 1
        assert stats['phase2']['discovered'] == 10
        assert stats['phase2']['processed'] == 7
        assert stats['overall']['total_discovered'] == 45
        assert stats['overall']['successfully_processed'] == 35
        assert stats['overall']['skipped_history'] == 4
        assert stats['overall']['no_new_torrents'] == 1
        assert stats['overall']['failed'] == 2

    def test_statistics_extraction_derives_overall_from_phase_completion(self, temp_dir):
        """Derive overall stats when spider log has phase summaries but no legacy overall lines."""
        log_path = os.path.join(temp_dir, 'spider.log')
        with open(log_path, 'w') as f:
            f.write("Phase 1 completed: 33 movies discovered, 12 processed, 21 skipped (history), 0 no new torrents, 0 failed\n")
            f.write("Phase 2 completed: 40 movies discovered, 17 processed, 22 skipped (history), 1 no new torrents, 0 failed\n")

        stats = extract_spider_statistics(log_path)

        assert stats['overall']['total_discovered'] == 73
        assert stats['overall']['successfully_processed'] == 29
        assert stats['overall']['skipped_history'] == 43
        assert stats['overall']['no_new_torrents'] == 1
        assert stats['overall']['failed'] == 0
    
    def test_statistics_extraction_old_format(self, temp_dir):
        """Test extracting statistics from spider log (old format for backwards compatibility)."""
        log_path = os.path.join(temp_dir, 'spider.log')
        with open(log_path, 'w') as f:
            f.write("Phase 1 completed: 35 found, 5 skipped (history), 30 written to CSV\n")
            f.write("Phase 2 completed: 10 found, 2 skipped (history), 8 written to CSV\n")
            f.write("Total entries found: 38\n")
            f.write("Successfully processed: 38\n")
            f.write("Skipped already parsed in previous runs: 10\n")
        
        stats = extract_spider_statistics(log_path)
        assert stats['phase1']['discovered'] == 35
        assert stats['phase1']['processed'] == 30
        assert stats['phase2']['discovered'] == 10
        assert stats['phase2']['processed'] == 8
        assert stats['overall']['total_discovered'] == 38
        assert stats['overall']['successfully_processed'] == 38
        assert stats['overall']['skipped_history'] == 10


class TestExtractUploaderStatistics:
    """Test cases for extract_uploader_statistics function."""
    
    def test_log_not_found(self, temp_dir):
        """Test with non-existent log file."""
        log_path = os.path.join(temp_dir, 'nonexistent.log')
        stats = extract_uploader_statistics(log_path)
        assert stats['total'] == 0
        assert stats['success'] == 0
    
    def test_statistics_extraction(self, temp_dir):
        """Test extracting statistics from uploader log."""
        log_path = os.path.join(temp_dir, 'uploader.log')
        with open(log_path, 'w') as f:
            f.write("Total torrents in CSV: 25\n")
            f.write("Successfully added: 22\n")
            f.write("Failed to add: 3\n")
            f.write("Hacked subtitle torrents: 5\n")
            f.write("Hacked no subtitle torrents: 3\n")
            f.write("Subtitle torrents: 10\n")
            f.write("No subtitle torrents: 4\n")
            f.write("Success rate: 88.0%\n")
        
        stats = extract_uploader_statistics(log_path)
        assert stats['total'] == 25
        assert stats['success'] == 22
        assert stats['failed'] == 3
        assert stats['hacked_sub'] == 5
        assert stats['hacked_nosub'] == 3
        assert stats['subtitle'] == 10
        assert stats['no_subtitle'] == 4
        assert stats['success_rate'] == 88.0


class TestExtractPikpakStatistics:
    """Test cases for extract_pikpak_statistics function."""
    
    def test_log_not_found(self, temp_dir):
        """Test with non-existent log file."""
        log_path = os.path.join(temp_dir, 'nonexistent.log')
        stats = extract_pikpak_statistics(log_path)
        assert stats['total_torrents'] == 0
    
    def test_statistics_extraction(self, temp_dir):
        """Test extracting statistics from PikPak log."""
        log_path = os.path.join(temp_dir, 'pikpak.log')
        with open(log_path, 'w') as f:
            f.write("Processing torrents older than 3 days\n")
            f.write("Found 15 torrents\n")
            f.write("Filtered 8 torrents older than 3 days\n")
            f.write("Successfully added to PikPak\n")
            f.write("Successfully added to PikPak\n")
            f.write("Removed from qBittorrent\n")
            f.write("Removed from qBittorrent\n")
            f.write("Failed to add\n")
        
        stats = extract_pikpak_statistics(log_path)
        assert stats['total_torrents'] == 15
        assert stats['filtered_old'] == 8
        assert stats['added_to_pikpak'] == 2
        assert stats['removed_from_qb'] == 2
        assert stats['failed'] == 1


class TestReportDisplayDatetime:
    """Workflow run start is used for email date when PIPELINE_WORKFLOW_RUN_STARTED_AT is set."""

    def test_subject_date_matches_trigger_day_across_midnight(self, monkeypatch):
        monkeypatch.setenv('PIPELINE_WORKFLOW_RUN_STARTED_AT', '2025-03-20T15:30:00Z')
        monkeypatch.setenv('TZ', 'Asia/Singapore')
        dt = get_report_display_datetime()
        assert dt.strftime('%Y%m%d') == '20250320'

    def test_fallback_when_env_unset(self, monkeypatch):
        monkeypatch.delenv('PIPELINE_WORKFLOW_RUN_STARTED_AT', raising=False)
        monkeypatch.delenv('TZ', raising=False)
        dt = get_report_display_datetime()
        assert dt.strftime('%Y-%m-%d')  # naive now(), still valid


class TestFormatEmailReport:
    """Test cases for format_email_report function."""
    
    def test_format_email_report(self):
        """Test email report formatting."""
        spider_stats = {
            'phase1': {'discovered': 20, 'processed': 15, 'skipped_history': 3, 'no_new_torrents': 0, 'failed': 0},
            'phase2': {'discovered': 10, 'processed': 8, 'skipped_history': 1, 'no_new_torrents': 0, 'failed': 0},
            'overall': {'total_discovered': 30, 'successfully_processed': 23, 'skipped_history': 4, 'no_new_torrents': 0, 'failed': 0}
        }
        uploader_stats = {
            'total': 23,
            'success': 20,
            'failed': 3,
            'hacked_sub': 5,
            'hacked_nosub': 2,
            'subtitle': 10,
            'no_subtitle': 3,
            'success_rate': 87.0
        }
        pikpak_stats = {
            'total_torrents': 10,
            'filtered_old': 5,
            'added_to_pikpak': 4,
            'removed_from_qb': 4,
            'failed': 1,
            'threshold_days': 3
        }
        ban_summary = "No banned proxies"
        
        result = format_email_report(spider_stats, uploader_stats, pikpak_stats, ban_summary)
        
        assert 'JavDB Pipeline Report' in result
        assert 'SPIDER STATISTICS' in result
        assert 'QBITTORRENT UPLOADER' in result
        assert 'PIKPAK BRIDGE' in result
        assert 'PROXY STATUS' in result
        assert '20' in result  # phase1 discovered
        assert '87.0%' in result  # success rate
        assert 'No banned proxies' in result
        assert 'No New Torrents' in result  # new field
        assert 'Skipped (Session)' not in result

    def test_format_email_report_uses_report_dt_in_header(self):
        spider_stats = {
            'phase1': {'discovered': 0, 'processed': 0, 'skipped_history': 0, 'no_new_torrents': 0, 'failed': 0},
            'phase2': {'discovered': 0, 'processed': 0, 'skipped_history': 0, 'no_new_torrents': 0, 'failed': 0},
            'overall': {'total_discovered': 0, 'successfully_processed': 0, 'skipped_history': 0, 'no_new_torrents': 0, 'failed': 0}
        }
        uploader_stats = {
            'total': 0, 'success': 0, 'failed': 0, 'hacked_sub': 0, 'hacked_nosub': 0,
            'subtitle': 0, 'no_subtitle': 0, 'success_rate': 0.0
        }
        pikpak_stats = {
            'total_torrents': 0, 'filtered_old': 0, 'added_to_pikpak': 0,
            'removed_from_qb': 0, 'failed': 0, 'threshold_days': 3
        }
        fixed_start = datetime(2025, 3, 20, 23, 30, 0, tzinfo=ZoneInfo('Asia/Singapore'))
        fixed_end = datetime(2025, 3, 21, 1, 15, 0, tzinfo=ZoneInfo('Asia/Singapore'))
        out = format_email_report(
            spider_stats, uploader_stats, pikpak_stats, 'none',
            show_spider=False, show_uploader=False, show_pikpak=False,
            report_dt=fixed_start,
            report_end_dt=fixed_end,
        )
        assert 'Started:  2025-03-20 23:30:00' in out
        assert 'Finished: 2025-03-21 01:15:00' in out

    def test_format_email_report_shows_redownload_breakdown(self):
        spider_stats = {
            'phase1': {'discovered': 0, 'processed': 0, 'skipped_history': 0, 'no_new_torrents': 0, 'failed': 0},
            'phase2': {'discovered': 0, 'processed': 0, 'skipped_history': 0, 'no_new_torrents': 0, 'failed': 0},
            'overall': {'total_discovered': 0, 'successfully_processed': 0, 'skipped_history': 0, 'no_new_torrents': 0, 'failed': 0}
        }
        uploader_stats = {
            'total': 0, 'success': 0, 'failed': 0, 'hacked_sub': 0, 'hacked_nosub': 0,
            'subtitle': 0, 'no_subtitle': 0, 'success_rate': 0.0
        }
        pikpak_stats = {
            'total_torrents': 0, 'filtered_old': 0, 'added_to_pikpak': 0,
            'removed_from_qb': 0, 'failed': 0, 'threshold_days': 3
        }
        dedup_stats = {
            'detected': 3,
            'deleted': 2,
            'failed': 1,
            'redownload_detected': 2,
            'redownload_deleted': 1,
            'deleted_items': [
                '  • [Redownload upgrade] IPZZ-414 [有码-无字] -> Re-download upgrade (no_subtitle: larger same-category torrent 3.52GB found)',
                '  • ABC-123 [有码-无字] -> Subtitle upgrade: replaced with subtitle torrent',
            ],
        }

        out = format_email_report(
            spider_stats, uploader_stats, pikpak_stats, 'none',
            show_spider=False, show_uploader=False, show_pikpak=False,
            dedup_stats=dedup_stats,
        )

        assert 'RCLONE DEDUP SUMMARY' in out
        assert 'Regular Upgrades:   1 detected, 1 deleted' in out
        assert 'Redownload Upgrade: 2 detected, 1 deleted' in out
        assert '[Redownload upgrade] IPZZ-414' in out


class TestExtractDedupStatistics:
    def test_extract_last_dedup_executor_run_includes_post_complete_summary(self, temp_dir):
        log_path = os.path.join(temp_dir, 'rclone_dedup.log')
        with open(log_path, 'w', encoding='utf-8') as f:
            f.write(
                "2026-04-26 00:59:08,094 - Rclone - INFO - RCLONE DEDUP EXECUTOR\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - DEDUP EXECUTOR COMPLETE\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - Pending rows: 15, unique paths: 15\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - Purged: 10, failed: 5, skipped (empty path): 2\n"
            )

        stats = _extract_last_dedup_executor_run(log_path)

        assert stats == {
            'start_time': '2026-04-26 00:59:08',
            'end_time': '2026-04-26 01:00:26',
            'pending': 15,
            'purged': 10,
            'failed': 5,
            'skipped': 2,
        }

    def test_extract_last_dedup_executor_run_skips_blank_lines_before_summary(self, temp_dir):
        log_path = os.path.join(temp_dir, 'rclone_dedup.log')
        with open(log_path, 'w', encoding='utf-8') as f:
            f.write(
                "2026-04-26 00:59:08,094 - Rclone - INFO - RCLONE DEDUP EXECUTOR\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - DEDUP EXECUTOR COMPLETE\n"
                "\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - Pending rows: 15, unique paths: 15\n"
                "\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - Purged: 10, failed: 5, skipped (empty path): 2\n"
            )

        stats = _extract_last_dedup_executor_run(log_path)

        assert stats == {
            'start_time': '2026-04-26 00:59:08',
            'end_time': '2026-04-26 01:00:26',
            'pending': 15,
            'purged': 10,
            'failed': 5,
            'skipped': 2,
        }

    def test_extract_last_dedup_executor_run_ignores_incomplete_trailing_run(self, temp_dir):
        log_path = os.path.join(temp_dir, 'rclone_dedup.log')
        with open(log_path, 'w', encoding='utf-8') as f:
            f.write(
                "2026-04-26 00:59:08,094 - Rclone - INFO - RCLONE DEDUP EXECUTOR\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - DEDUP EXECUTOR COMPLETE\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - Pending rows: 15, unique paths: 15\n"
                "2026-04-26 01:00:26,894 - Rclone - INFO - Purged: 10, failed: 5, skipped (empty path): 2\n"
                "2026-04-26 02:00:00,000 - Rclone - INFO - RCLONE DEDUP EXECUTOR\n"
                "2026-04-26 02:00:01,000 - Rclone - INFO - Pending rows: 99, unique paths: 99\n"
            )

        stats = _extract_last_dedup_executor_run(log_path)

        assert stats == {
            'start_time': '2026-04-26 00:59:08',
            'end_time': '2026-04-26 01:00:26',
            'pending': 15,
            'purged': 10,
            'failed': 5,
            'skipped': 2,
        }

    def test_extract_dedup_statistics_filters_items_to_executor_window(self, temp_dir, monkeypatch):
        import javdb.infra.config as config_helper
        import javdb.integrations.notify.email.log_analysis as email_notification

        monkeypatch.setattr(config_helper, 'use_sqlite', lambda: False)

        log_path = os.path.join(temp_dir, 'rclone_dedup.log')
        with open(log_path, 'w', encoding='utf-8') as f:
            f.write(
                "2026-03-25 21:54:00,000 - Rclone - INFO - RCLONE DEDUP EXECUTOR\n"
                "2026-03-25 22:00:00,000 - Rclone - INFO - DEDUP EXECUTOR COMPLETE\n"
                "2026-03-25 22:00:00,000 - Rclone - INFO - Pending rows: 2, unique paths: 2\n"
                "2026-03-25 22:00:00,000 - Rclone - INFO - Purged: 1, failed: 1, skipped (empty path): 0\n"
            )
        monkeypatch.setattr(email_notification, 'DEDUP_LOG_FILE', log_path)

        csv_path = os.path.join(temp_dir, 'dedup_history.csv')
        with open(csv_path, 'w', encoding='utf-8') as f:
            f.write(
                'video_code,existing_sensor,existing_subtitle,existing_gdrive_path,'
                'existing_folder_size,new_torrent_category,deletion_reason,'
                'detect_datetime,is_deleted,delete_datetime\n'
            )
            f.write(
                'IPZZ-414,有码,无字,/old/ipzz414,1513977000,no_subtitle,'
                '"Re-download upgrade (no_subtitle: larger same-category torrent 3.52GB found)",'
                '2026-03-25 21:55:00,True,2026-03-25 21:56:00\n'
            )
            f.write(
                'ABC-123,有码,无字,/old/abc123,1111111111,subtitle,'
                '"Subtitle upgrade: replaced with subtitle torrent",'
                '2026-03-25 21:57:00,False,\n'
            )
            f.write(
                'LATE-999,有码,无字,/old/late999,999999999,no_subtitle,'
                '"Re-download upgrade (no_subtitle: larger same-category torrent 3.52GB found)",'
                '2026-03-25 22:05:00,True,2026-03-25 22:06:00\n'
            )

        stats = extract_dedup_statistics(csv_path, session_start_time='2026-03-25 21:00:00')

        assert stats['detected'] == 2
        assert stats['deleted'] == 1
        assert stats['failed'] == 1
        assert stats['redownload_detected'] == 1
        assert stats['redownload_deleted'] == 1
        assert len(stats['deleted_items']) == 1
        assert 'IPZZ-414' in stats['deleted_items'][0]

    def test_extract_dedup_statistics_lists_items_detected_before_executor(self, temp_dir, monkeypatch):
        """The spider detects records before the executor starts, some of them nights earlier."""
        import javdb.infra.config as config_helper

        monkeypatch.setattr(config_helper, 'use_sqlite', lambda: False)

        log_path = os.path.join(temp_dir, 'rclone_dedup.log')
        with open(log_path, 'w', encoding='utf-8') as f:
            f.write(
                "2026-12-30 20:50:00,000 - Rclone - INFO - RCLONE DEDUP EXECUTOR\n"
                "2026-12-30 20:55:00,000 - Rclone - INFO - DEDUP EXECUTOR COMPLETE\n"
                "2026-12-30 20:55:00,000 - Rclone - INFO - Pending rows: 3, unique paths: 2\n"
                "2026-12-30 20:55:00,000 - Rclone - INFO - Purged: 2, failed: 0, skipped (empty path or held): 1\n"
            )
        monkeypatch.setattr(email_notification, 'DEDUP_LOG_FILE', log_path)

        csv_path = os.path.join(temp_dir, 'dedup_history.csv')
        with open(csv_path, 'w', encoding='utf-8') as f:
            f.write(
                'video_code,existing_sensor,existing_subtitle,deletion_reason,'
                'detect_datetime,is_deleted,delete_datetime\n'
                'TONIGHT-1,有码,无字,Subtitle upgrade,2026-12-30 20:10:00,True,2026-12-30 20:51:00\n'
                'HELD-2,有码,无字,Re-download upgrade (x),2026-12-28 20:10:00,True,2026-12-30 20:52:00\n'
                'PENDING-3,有码,无字,Re-download upgrade (x),2026-11-22 20:06:59,False,\n'
                'OLD-4,有码,无字,Re-download upgrade (x),2026-12-28 20:10:00,True,2026-12-28 20:51:00\n'
            )

        stats = extract_dedup_statistics(csv_path)

        assert [i.split(' [有码')[0].split()[-1] for i in stats['deleted_items']] == ['TONIGHT-1', 'HELD-2']
        assert (stats['detected'], stats['deleted'], stats['failed']) == (3, 2, 0)
        assert (stats['redownload_detected'], stats['redownload_deleted']) == (2, 1)

    def test_extract_dedup_statistics_tracks_redownload_upgrades(self, temp_dir, monkeypatch):
        import javdb.infra.config as config_helper

        monkeypatch.setattr(config_helper, 'use_sqlite', lambda: False)
        monkeypatch.setattr(email_notification, 'DEDUP_LOG_FILE', '/nonexistent/path')

        csv_path = os.path.join(temp_dir, 'dedup_history.csv')
        with open(csv_path, 'w', encoding='utf-8') as f:
            f.write(
                'video_code,existing_sensor,existing_subtitle,existing_gdrive_path,'
                'existing_folder_size,new_torrent_category,deletion_reason,'
                'detect_datetime,is_deleted,delete_datetime\n'
            )
            f.write(
                'IPZZ-414,有码,无字,/old/ipzz414,1513977000,no_subtitle,'
                '"Re-download upgrade (no_subtitle: larger same-category torrent 3.52GB found)",'
                '2026-03-25 21:55:00,True,2026-03-25 22:10:00\n'
            )
            f.write(
                'IPZZ-414,有码,无字,/older/ipzz414,1413977000,no_subtitle,'
                '"Re-download upgrade (no_subtitle: larger same-category torrent 3.52GB found)",'
                '2026-03-25 21:56:00,False,\n'
            )
            f.write(
                'ABC-123,有码,无字,/old/abc123,1111111111,subtitle,'
                '"Subtitle upgrade: replaced with subtitle torrent",'
                '2026-03-25 21:57:00,True,2026-03-25 22:12:00\n'
            )
            f.write(
                'OLD-999,有码,无字,/old/old999,999999999,no_subtitle,'
                '"Re-download upgrade (no_subtitle: larger same-category torrent 3.52GB found)",'
                '2026-03-24 21:00:00,True,2026-03-24 21:10:00\n'
            )

        stats = extract_dedup_statistics(csv_path, session_start_time='2026-03-25 21:54:00')

        assert stats['detected'] == 3
        assert stats['deleted'] == 2
        assert stats['failed'] == 1
        assert stats['redownload_detected'] == 2
        assert stats['redownload_deleted'] == 1
        assert stats['deleted_items'][0].startswith('  • [Redownload upgrade] IPZZ-414')
