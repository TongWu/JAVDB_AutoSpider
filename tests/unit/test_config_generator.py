"""
Unit tests for the config_generator module.
"""

import os
import sys
import pytest
import tempfile
from unittest.mock import patch

# Add project root to path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, project_root)

from javdb.infra.config_generator import (
    get_env,
    get_env_int,
    get_env_float,
    get_env_bool,
    get_env_bool_optional,
    get_env_json,
    format_python_value,
    get_config_map,
    generate_config_content,
    mask_sensitive_values,
    resolve_proxy_modules,
    write_config,
    EMPTY_PLACEHOLDERS
)


class TestGetEnv:
    """Tests for get_env function."""
    
    def test_returns_value_from_var_prefix(self):
        """Should return value from VAR_ prefixed environment variable."""
        with patch.dict(os.environ, {'VAR_TEST_VAR': 'test_value'}):
            assert get_env('TEST_VAR', 'default') == 'test_value'
    
    def test_returns_value_from_direct_env(self):
        """Should return value from direct environment variable when VAR_ not set."""
        env = {'TEST_VAR': 'direct_value'}
        # Ensure VAR_TEST_VAR is not set
        with patch.dict(os.environ, env, clear=True):
            assert get_env('TEST_VAR', 'default') == 'direct_value'
    
    def test_returns_default_when_not_set(self):
        """Should return default when environment variable is not set."""
        env = {}
        with patch.dict(os.environ, env, clear=True):
            assert get_env('NONEXISTENT_VAR', 'default') == 'default'
    
    def test_returns_empty_for_empty_placeholder(self):
        """Should return empty string for __EMPTY__ placeholder."""
        with patch.dict(os.environ, {'VAR_TEST_VAR': '__EMPTY__'}):
            assert get_env('TEST_VAR', 'default') == ''
    
    def test_returns_empty_for_null_placeholder(self):
        """Should return empty string for __NULL__ placeholder."""
        with patch.dict(os.environ, {'VAR_TEST_VAR': '__NULL__'}):
            assert get_env('TEST_VAR', 'default') == ''
    
    def test_returns_empty_for_none_placeholder(self):
        """Should return empty string for 'none' placeholder."""
        with patch.dict(os.environ, {'VAR_TEST_VAR': 'none'}):
            assert get_env('TEST_VAR', 'default') == ''


class TestGetEnvInt:
    """Tests for get_env_int function."""
    
    def test_returns_integer_value(self):
        """Should return integer value from environment variable."""
        with patch.dict(os.environ, {'VAR_INT_VAR': '42'}):
            assert get_env_int('INT_VAR', 0) == 42
    
    def test_returns_default_for_invalid_value(self):
        """Should return default for non-integer value."""
        with patch.dict(os.environ, {'VAR_INT_VAR': 'not_a_number'}):
            assert get_env_int('INT_VAR', 100) == 100
    
    def test_returns_default_for_empty_value(self):
        """Should return default for empty value."""
        with patch.dict(os.environ, {'VAR_INT_VAR': ''}):
            assert get_env_int('INT_VAR', 50) == 50
    
    def test_returns_default_for_empty_placeholder(self):
        """Should return default for __EMPTY__ placeholder."""
        with patch.dict(os.environ, {'VAR_INT_VAR': '__EMPTY__'}):
            assert get_env_int('INT_VAR', 25) == 25


class TestGetEnvFloat:
    """Tests for get_env_float function."""
    
    def test_returns_float_value(self):
        """Should return float value from environment variable."""
        with patch.dict(os.environ, {'VAR_FLOAT_VAR': '3.14'}):
            assert get_env_float('FLOAT_VAR', 0.0) == 3.14
    
    def test_returns_default_for_invalid_value(self):
        """Should return default for non-float value."""
        with patch.dict(os.environ, {'VAR_FLOAT_VAR': 'not_a_float'}):
            assert get_env_float('FLOAT_VAR', 1.5) == 1.5
    
    def test_returns_integer_as_float(self):
        """Should return integer as float."""
        with patch.dict(os.environ, {'VAR_FLOAT_VAR': '10'}):
            assert get_env_float('FLOAT_VAR', 0.0) == 10.0


class TestGetEnvBool:
    """Tests for get_env_bool function."""
    
    def test_returns_true_for_true_string(self):
        """Should return True for 'true' string."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': 'true'}):
            assert get_env_bool('BOOL_VAR', False) is True
    
    def test_returns_true_for_yes_string(self):
        """Should return True for 'yes' string."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': 'yes'}):
            assert get_env_bool('BOOL_VAR', False) is True
    
    def test_returns_true_for_one_string(self):
        """Should return True for '1' string."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': '1'}):
            assert get_env_bool('BOOL_VAR', False) is True
    
    def test_returns_false_for_false_string(self):
        """Should return False for 'false' string."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': 'false'}):
            assert get_env_bool('BOOL_VAR', True) is False
    
    def test_returns_false_for_no_string(self):
        """Should return False for 'no' string."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': 'no'}):
            assert get_env_bool('BOOL_VAR', True) is False
    
    def test_returns_default_for_empty_placeholder(self):
        """Should return default for __EMPTY__ placeholder."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': '__empty__'}):
            assert get_env_bool('BOOL_VAR', True) is True
    
    def test_case_insensitive(self):
        """Should be case insensitive."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': 'TRUE'}):
            assert get_env_bool('BOOL_VAR', False) is True


class TestGetEnvBoolOptional:
    """Tests for get_env_bool_optional function."""

    def test_returns_none_when_unset(self):
        with patch.dict(os.environ, {}, clear=True):
            assert get_env_bool_optional('BOOL_VAR') is None

    def test_returns_true_when_set(self):
        with patch.dict(os.environ, {'VAR_BOOL_VAR': 'true'}, clear=True):
            assert get_env_bool_optional('BOOL_VAR') is True

    def test_returns_false_when_set(self):
        with patch.dict(os.environ, {'VAR_BOOL_VAR': 'false'}, clear=True):
            assert get_env_bool_optional('BOOL_VAR') is False


class TestGetEnvJson:
    """Tests for get_env_json function."""
    
    def test_returns_parsed_json_list(self):
        """Should return parsed JSON list."""
        with patch.dict(os.environ, {'VAR_JSON_VAR': '["a", "b", "c"]'}):
            assert get_env_json('JSON_VAR', []) == ['a', 'b', 'c']
    
    def test_returns_parsed_json_dict(self):
        """Should return parsed JSON dict."""
        with patch.dict(os.environ, {'VAR_JSON_VAR': '{"key": "value"}'}):
            assert get_env_json('JSON_VAR', {}) == {'key': 'value'}
    
    def test_returns_default_for_invalid_json(self):
        """Should return default for invalid JSON."""
        with patch.dict(os.environ, {'VAR_JSON_VAR': 'not valid json'}):
            assert get_env_json('JSON_VAR', ['default']) == ['default']
    
    def test_returns_default_for_empty_value(self):
        """Should return default for empty value."""
        with patch.dict(os.environ, {'VAR_JSON_VAR': ''}):
            assert get_env_json('JSON_VAR', ['default']) == ['default']


class TestFormatPythonValue:
    """Tests for format_python_value function."""
    
    def test_formats_string_with_repr(self):
        """Should format string with repr (single quotes)."""
        assert format_python_value('test') == "'test'"
    
    def test_formats_boolean_true(self):
        """Should format True as 'True'."""
        assert format_python_value(True) == 'True'
    
    def test_formats_boolean_false(self):
        """Should format False as 'False'."""
        assert format_python_value(False) == 'False'
    
    def test_formats_list_as_json(self):
        """Should format list as JSON."""
        assert format_python_value(['a', 'b']) == '["a", "b"]'
    
    def test_formats_dict_as_json(self):
        """Should format dict as JSON."""
        result = format_python_value({'key': 'value'})
        assert result == '{"key": "value"}'
    
    def test_formats_none(self):
        """Should format None as 'None'."""
        assert format_python_value(None) == 'None'
    
    def test_formats_integer(self):
        """Should format integer as string."""
        assert format_python_value(42) == '42'
    
    def test_formats_float(self):
        """Should format float as string."""
        assert format_python_value(3.14) == '3.14'


class TestGetConfigMap:
    """Tests for get_config_map function."""
    
    def test_returns_list_of_tuples(self):
        """Should return a list of 5-element tuples."""
        config_map = get_config_map()
        assert isinstance(config_map, list)
        assert all(len(item) == 5 for item in config_map)
    
    def test_github_actions_mode_has_empty_git_password(self):
        """Should have empty GIT_PASSWORD in GitHub Actions mode."""
        config_map = get_config_map(github_actions_mode=True)
        git_password_entry = next(
            (item for item in config_map if item[0] == 'GIT_PASSWORD'),
            None
        )
        assert git_password_entry is not None
        # In GitHub Actions mode, env_name should be None (hardcoded)
        assert git_password_entry[1] is None
    
    def test_local_mode_has_git_password_from_env(self):
        """Should read GIT_PASSWORD from env in local mode."""
        config_map = get_config_map(github_actions_mode=False)
        git_password_entry = next(
            (item for item in config_map if item[0] == 'GIT_PASSWORD'),
            None
        )
        assert git_password_entry is not None
        # In local mode, env_name should be 'GIT_PASSWORD'
        assert git_password_entry[1] == 'GIT_PASSWORD'
    
    def test_contains_expected_sections(self):
        """Should contain expected configuration sections."""
        config_map = get_config_map()
        sections = set(item[4] for item in config_map)
        expected_sections = {
            'GIT CONFIGURATION',
            'QBITTORRENT CONFIGURATION',
            'SMTP CONFIGURATION',
            'PROXY CONFIGURATION',
            'SPIDER CONFIGURATION',
        }
        assert expected_sections.issubset(sections)

    def test_contains_rclone_section(self):
        """Should contain RCLONE CONFIGURATION section with expected keys."""
        config_map = get_config_map()
        rclone_entries = [item for item in config_map if item[4] == 'RCLONE CONFIGURATION']
        rclone_keys = {item[0] for item in rclone_entries}
        assert 'RCLONE_CONFIG_BASE64' in rclone_keys
        assert 'RCLONE_FOLDER_PATH' in rclone_keys

    def test_contains_dedup_section(self):
        """Should contain DEDUP CONFIGURATION section with expected keys."""
        config_map = get_config_map()
        dedup_entries = [item for item in config_map if item[4] == 'DEDUP CONFIGURATION']
        dedup_keys = {item[0] for item in dedup_entries}
        assert 'RCLONE_INVENTORY_CSV' in dedup_keys
        assert 'DEDUP_CSV' in dedup_keys
        assert 'DEDUP_DIR' in dedup_keys
        assert 'DEDUP_LOG_FILE' in dedup_keys

    def test_rclone_folder_path_default(self):
        """RCLONE_FOLDER_PATH should default to 'gdrive:' (remote root)."""
        config_map = get_config_map()
        entry = next(item for item in config_map if item[0] == 'RCLONE_FOLDER_PATH')
        assert entry[3] == 'gdrive:'

    def test_contains_login_proxy_name(self):
        """Should expose LOGIN_PROXY_NAME under PROXY CONFIGURATION."""
        config_map = get_config_map()
        entry = next((item for item in config_map if item[0] == 'LOGIN_PROXY_NAME'), None)
        assert entry is not None
        assert entry[4] == 'PROXY CONFIGURATION'
        assert entry[1] == 'LOGIN_PROXY_NAME'

    def test_share_login_session_defaults_on_and_can_be_switched_off(self, monkeypatch):
        entry = next(item for item in get_config_map() if item[0] == 'SHARE_LOGIN_SESSION')
        _, env_name, reader, default, _ = entry
        monkeypatch.delenv('VAR_SHARE_LOGIN_SESSION', raising=False)
        monkeypatch.delenv('SHARE_LOGIN_SESSION', raising=False)
        assert reader(env_name, default) is True
        monkeypatch.setenv('VAR_SHARE_LOGIN_SESSION', 'False')
        assert reader(env_name, default) is False

    def test_contains_movie_claim_enabled(self):
        """Should expose MOVIE_CLAIM_ENABLED for generated config.py."""
        config_map = get_config_map()
        entry = next((item for item in config_map if item[0] == 'MOVIE_CLAIM_ENABLED'), None)
        assert entry is not None
        assert entry[1] == 'MOVIE_CLAIM_ENABLED'
        assert entry[3] == 'auto'

    def test_contains_runner_registry_enabled(self):
        """Should expose RUNNER_REGISTRY_ENABLED with safe 'false' default.

        The default must stay 'false' so existing single-runner workflows
        keep their historic behaviour: enabling cohort signalling has to
        be an explicit opt-in via the GH variable.
        """
        config_map = get_config_map()
        entry = next(
            (item for item in config_map if item[0] == 'RUNNER_REGISTRY_ENABLED'),
            None,
        )
        assert entry is not None, (
            "RUNNER_REGISTRY_ENABLED missing from config_map; "
            "ingestion workflows cannot opt into RunnerRegistry"
        )
        assert entry[1] == 'RUNNER_REGISTRY_ENABLED'
        assert entry[3] == 'false'
        assert entry[4] == 'RUNNER REGISTRY CONFIGURATION'

    def test_contains_torrent_quality_evidence_keys(self):
        """Should expose torrent quality evidence config under its own section."""
        config_map = get_config_map()
        entries = {item[0]: item for item in config_map if item[0] in {
            'TORRENT_QUALITY_EVIDENCE_ENABLED',
            'TORRENT_QUALITY_POLICY_MODE',
            'TORRENT_QUALITY_CATEGORIES',
        }}

        assert entries['TORRENT_QUALITY_EVIDENCE_ENABLED'][1] == 'TORRENT_QUALITY_EVIDENCE_ENABLED'
        assert entries['TORRENT_QUALITY_EVIDENCE_ENABLED'][3] is False
        assert entries['TORRENT_QUALITY_EVIDENCE_ENABLED'][4] == 'TORRENT QUALITY EVIDENCE'

        assert entries['TORRENT_QUALITY_POLICY_MODE'][1] == 'TORRENT_QUALITY_POLICY_MODE'
        assert entries['TORRENT_QUALITY_POLICY_MODE'][3] == 'shadow'
        assert entries['TORRENT_QUALITY_POLICY_MODE'][4] == 'TORRENT QUALITY EVIDENCE'

        assert entries['TORRENT_QUALITY_CATEGORIES'][1] == 'TORRENT_QUALITY_CATEGORIES'
        assert entries['TORRENT_QUALITY_CATEGORIES'][3] == ''
        assert entries['TORRENT_QUALITY_CATEGORIES'][4] == 'TORRENT QUALITY EVIDENCE'


class TestNotifyBackends:
    """ADR-039: NOTIFY_BACKENDS / TELEGRAM_* must reach the generated config.py.

    cfg() only reads the generated config.py (never env directly), so without
    these entries the pluggable notify backends are dead in the GH Actions path.
    """

    def test_config_map_contains_notify_backend_entries(self):
        config_map = get_config_map()
        by_name = {item[0]: item for item in config_map}
        assert by_name['NOTIFY_BACKENDS'][1] == 'NOTIFY_BACKENDS_JSON'
        assert by_name['NOTIFY_BACKENDS'][3] == ['email']
        assert by_name['NOTIFY_BACKENDS'][4] == 'NOTIFICATION BACKENDS'
        assert by_name['TELEGRAM_BOT_TOKEN'][1] == 'TELEGRAM_BOT_TOKEN'
        assert by_name['TELEGRAM_BOT_TOKEN'][3] == ''
        assert by_name['TELEGRAM_CHAT_ID'][1] == 'TELEGRAM_CHAT_ID'

    def test_generated_config_defaults_to_email_only(self):
        with patch.dict(os.environ, {}, clear=True):
            content = generate_config_content()
        assert 'NOTIFY_BACKENDS = ["email"]' in content
        assert "TELEGRAM_BOT_TOKEN = ''" in content
        assert "TELEGRAM_CHAT_ID = ''" in content

    def test_generated_config_honours_env_overrides(self):
        env = {
            'VAR_NOTIFY_BACKENDS_JSON': '["email", "telegram"]',
            'VAR_TELEGRAM_BOT_TOKEN': '123:ABC',
            'VAR_TELEGRAM_CHAT_ID': '-100123',
        }
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
        assert 'NOTIFY_BACKENDS = ["email", "telegram"]' in content
        assert "TELEGRAM_BOT_TOKEN = '123:ABC'" in content
        assert "TELEGRAM_CHAT_ID = '-100123'" in content


class TestMagnetSources:
    """ADR-054 WS3: MAGNET_SOURCES must reach generated config.py and API metadata."""

    def test_config_map_contains_magnet_source_entries(self):
        config_map = get_config_map()
        by_name = {item[0]: item for item in config_map}

        assert by_name['MAGNET_SOURCES'][1] == 'MAGNET_SOURCES_JSON'
        assert by_name['MAGNET_SOURCES'][2] is get_env_json
        assert by_name['MAGNET_SOURCES'][3] == []
        assert by_name['MAGNET_SOURCES'][4] == 'MAGNET SOURCES / INDEXERS'

        assert by_name['JAVBUS_BASE_URL'][1] == 'JAVBUS_BASE_URL'
        assert by_name['JAVBUS_BASE_URL'][3] == 'https://www.javbus.com'
        assert by_name['JAVBUS_BASE_URL'][4] == 'MAGNET SOURCES / INDEXERS'

        assert by_name['SUKEBEI_BASE_URL'][1] == 'SUKEBEI_BASE_URL'
        assert by_name['SUKEBEI_BASE_URL'][3] == 'https://sukebei.nyaa.si'
        assert by_name['SUKEBEI_BASE_URL'][4] == 'MAGNET SOURCES / INDEXERS'

        assert by_name['MAGNET_SOURCES_USE_PROXY'][1] == 'MAGNET_SOURCES_USE_PROXY'
        assert by_name['MAGNET_SOURCES_USE_PROXY'][2] is get_env_bool
        assert by_name['MAGNET_SOURCES_USE_PROXY'][3] is True
        assert by_name['MAGNET_SOURCES_USE_PROXY'][4] == 'MAGNET SOURCES / INDEXERS'

        assert by_name['MAGNET_SOURCE_TIMEOUT_SECONDS'][1] == 'MAGNET_SOURCE_TIMEOUT_SECONDS'
        assert by_name['MAGNET_SOURCE_TIMEOUT_SECONDS'][2] is get_env_float
        assert by_name['MAGNET_SOURCE_TIMEOUT_SECONDS'][3] == 10.0
        assert by_name['MAGNET_SOURCE_TIMEOUT_SECONDS'][4] == 'MAGNET SOURCES / INDEXERS'

    def test_generated_config_defaults_to_feature_off_and_proxy_on(self):
        with patch.dict(os.environ, {}, clear=True):
            content = generate_config_content()

        assert '# MAGNET SOURCES / INDEXERS' in content
        assert 'MAGNET_SOURCES = []' in content
        assert "JAVBUS_BASE_URL = 'https://www.javbus.com'" in content
        assert "SUKEBEI_BASE_URL = 'https://sukebei.nyaa.si'" in content
        assert 'MAGNET_SOURCES_USE_PROXY = True' in content
        assert 'MAGNET_SOURCE_TIMEOUT_SECONDS = 10.0' in content

    def test_generated_config_honours_env_overrides(self):
        env = {
            'VAR_MAGNET_SOURCES_JSON': '["javbus", "sukebei"]',
            'VAR_JAVBUS_BASE_URL': 'https://javbus.example.test',
            'VAR_SUKEBEI_BASE_URL': 'https://sukebei.example.test',
            'VAR_MAGNET_SOURCES_USE_PROXY': 'false',
            'VAR_MAGNET_SOURCE_TIMEOUT_SECONDS': '3.5',
        }
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()

        assert 'MAGNET_SOURCES = ["javbus", "sukebei"]' in content
        assert "JAVBUS_BASE_URL = 'https://javbus.example.test'" in content
        assert "SUKEBEI_BASE_URL = 'https://sukebei.example.test'" in content
        assert 'MAGNET_SOURCES_USE_PROXY = False' in content
        assert 'MAGNET_SOURCE_TIMEOUT_SECONDS = 3.5' in content


class TestGenerateConfigContent:
    """Tests for generate_config_content function."""
    
    def test_generates_valid_python_syntax(self):
        """Should generate valid Python syntax."""
        env = {}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
            # Should be able to compile without syntax errors
            compile(content, '<string>', 'exec')
    
    def test_includes_header_comment(self):
        """Should include header comment."""
        env = {}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
            assert '# JavDB Auto Spider' in content
    
    def test_includes_section_headers(self):
        """Should include section headers."""
        env = {}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
            assert '# GIT CONFIGURATION' in content
            assert '# QBITTORRENT CONFIGURATION' in content

    def test_includes_torrent_quality_evidence_section(self):
        """Should include torrent quality evidence settings in generated config."""
        env = {}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
            assert '# TORRENT QUALITY EVIDENCE' in content
            assert "TORRENT_QUALITY_EVIDENCE_ENABLED = False" in content
            assert "TORRENT_QUALITY_POLICY_MODE = 'shadow'" in content
            assert "TORRENT_QUALITY_CATEGORIES = ''" in content

    def test_torrent_quality_evidence_env_overrides(self):
        """Should generate torrent quality evidence values from env overrides."""
        env = {
            'VAR_TORRENT_QUALITY_EVIDENCE_ENABLED': 'true',
            'VAR_TORRENT_QUALITY_POLICY_MODE': 'shadow',
            'VAR_TORRENT_QUALITY_CATEGORIES': '["Daily Ingestion"]',
        }
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
            assert "TORRENT_QUALITY_EVIDENCE_ENABLED = True" in content
            assert "TORRENT_QUALITY_POLICY_MODE = 'shadow'" in content
            assert 'TORRENT_QUALITY_CATEGORIES = \'["Daily Ingestion"]\'' in content

    def test_config_example_describes_torrent_quality_categories_as_json_array(self):
        """Should document TORRENT_QUALITY_CATEGORIES using the consumer format."""
        example_path = os.path.join(project_root, 'config.py.example')
        with open(example_path, encoding='utf-8') as f:
            content = f.read()

        key_index = content.index("TORRENT_QUALITY_CATEGORIES = ''")
        section_snippet = content[max(0, key_index - 300):key_index]
        assert "Optional JSON array of qBittorrent categories" in section_snippet
        assert "direct collection skips" in section_snippet
        assert "than scanning every qBittorrent category" in section_snippet
        assert "comma-separated category allowlist" not in section_snippet
        assert "collect evidence for all configured qBittorrent categories" not in section_snippet
    
    def test_github_actions_mode_note(self):
        """Should include GitHub Actions note in that mode."""
        env = {}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content(github_actions_mode=True)
            assert 'GIT_PASSWORD is empty' in content

    def test_defaults_proxy_modules_to_spider(self):
        """Should default PROXY_MODULES to ['spider']."""
        with patch.dict(os.environ, {}, clear=True):
            content = generate_config_content()
            assert 'PROXY_MODULES = ["spider"]' in content


class TestResolveProxyModules:
    """Tests for per-module proxy override resolution."""

    def test_uses_json_modules_when_no_switches_provided(self):
        env = {'VAR_PROXY_MODULES_JSON': '["qbittorrent"]'}
        with patch.dict(os.environ, env, clear=True):
            assert resolve_proxy_modules(['spider']) == ['qbittorrent']

    def test_switches_override_json_modules(self):
        env = {
            'VAR_PROXY_MODULES_JSON': '["all"]',
            'VAR_PROXY_SPIDER_ENABLED': 'true',
            'VAR_PROXY_QBITTORRENT_ENABLED': 'false',
            'VAR_PROXY_PIKPAK_ENABLED': 'true',
        }
        with patch.dict(os.environ, env, clear=True):
            assert resolve_proxy_modules(['spider']) == ['spider', 'pikpak']

    def test_partial_switches_fall_back_to_json_modules(self):
        env = {
            'VAR_PROXY_MODULES_JSON': '["qbittorrent"]',
            'VAR_PROXY_PIKPAK_ENABLED': 'true',
        }
        with patch.dict(os.environ, env, clear=True):
            assert resolve_proxy_modules(['spider']) == ['qbittorrent', 'pikpak']


class TestMaskSensitiveValues:
    """Tests for mask_sensitive_values function."""
    
    def test_masks_password_values(self):
        """Should mask password values."""
        content = "QB_PASSWORD = 'my_secret_password'"
        masked = mask_sensitive_values(content)
        assert 'my_secret_password' not in masked
        assert '***MASKED***' in masked
    
    def test_masks_github_tokens(self):
        """Should mask GitHub personal access tokens."""
        content = "TOKEN = 'ghp_1234567890abcdefghijklmnopqrstuvwxyz12345'"
        masked = mask_sensitive_values(content)
        assert 'ghp_1234567890' not in masked
        assert 'ghp_***MASKED***' in masked
    
    def test_masks_cookies(self):
        """Should mask cookie values."""
        content = "JAVDB_SESSION_COOKIE = 'session_id=abc123xyz'"
        masked = mask_sensitive_values(content)
        assert 'session_id=abc123xyz' not in masked
        assert '***MASKED***' in masked
    
    def test_masks_proxy_pool(self):
        """Should mask proxy pool values."""
        content = "PROXY_POOL = [{'host': '192.168.1.1', 'password': 'secret'}]"
        masked = mask_sensitive_values(content)
        assert '192.168.1.1' not in masked
        assert '***MASKED***' in masked
    
    def test_preserves_non_sensitive_values(self):
        """Should preserve non-sensitive values."""
        content = "LOG_LEVEL = 'INFO'\nPAGE_START = 1"
        masked = mask_sensitive_values(content)
        assert "LOG_LEVEL = 'INFO'" in masked
        assert "PAGE_START = 1" in masked

    def test_masks_api_key_values(self):
        """Should mask generic API key values."""
        content = "OPS_DIAGNOSIS_API_KEY = 'ops-secret'\nOPS_DIAGNOSIS_MODEL = 'fallback'"
        masked = mask_sensitive_values(content)
        assert "ops-secret" not in masked
        assert "OPS_DIAGNOSIS_API_KEY = '***MASKED***'" in masked
        assert "OPS_DIAGNOSIS_MODEL = 'fallback'" in masked

    def test_masks_telegram_bot_token(self):
        """Should mask TELEGRAM_BOT_TOKEN (ADR-039) but leave the chat id."""
        content = "TELEGRAM_BOT_TOKEN = '123456:ABCDEF'\nTELEGRAM_CHAT_ID = '-100999'"
        masked = mask_sensitive_values(content)
        assert "123456:ABCDEF" not in masked
        assert "TELEGRAM_BOT_TOKEN = '***MASKED***'" in masked
        assert "TELEGRAM_CHAT_ID = '-100999'" in masked


class TestWriteConfig:
    """Tests for write_config function."""
    
    def test_writes_config_file(self):
        """Should write config file to specified path."""
        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
            temp_path = f.name
        
        try:
            env = {}
            with patch.dict(os.environ, env, clear=True):
                result = write_config(output_path=temp_path, show_masked=False)
                assert result is True
                
                # Verify file was created and has content
                with open(temp_path, 'r') as f:
                    content = f.read()
                assert len(content) > 0
                assert '# JavDB Auto Spider' in content
        finally:
            os.unlink(temp_path)
    
    def test_dry_run_does_not_write_file(self):
        """Should not write file in dry run mode."""
        # Use a path that doesn't exist
        temp_path = '/tmp/test_config_dry_run_should_not_exist.py'
        
        try:
            env = {}
            with patch.dict(os.environ, env, clear=True):
                result = write_config(output_path=temp_path, dry_run=True, show_masked=False)
                assert result is True
                
                # File should not exist
                assert not os.path.exists(temp_path)
        finally:
            # Cleanup just in case
            if os.path.exists(temp_path):
                os.unlink(temp_path)
    
    def test_github_actions_mode_empty_git_password(self):
        """Should have empty GIT_PASSWORD in GitHub Actions mode."""
        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
            temp_path = f.name
        
        try:
            env = {}
            with patch.dict(os.environ, env, clear=True):
                write_config(output_path=temp_path, github_actions_mode=True, show_masked=False)
                
                with open(temp_path, 'r') as f:
                    content = f.read()
                
                # GIT_PASSWORD should be empty string
                assert "GIT_PASSWORD = ''" in content
        finally:
            os.unlink(temp_path)


class TestEmptyPlaceholders:
    """Tests for EMPTY_PLACEHOLDERS constant."""
    
    def test_contains_common_empty_values(self):
        """Should contain common empty placeholder values."""
        assert '__EMPTY__' in EMPTY_PLACEHOLDERS
        assert '__NULL__' in EMPTY_PLACEHOLDERS
        assert 'null' in EMPTY_PLACEHOLDERS
        assert 'none' in EMPTY_PLACEHOLDERS
        assert 'NULL' in EMPTY_PLACEHOLDERS
        assert 'NONE' in EMPTY_PLACEHOLDERS


class TestGetEnvFloatExtended:
    """Extended tests for get_env_float function."""
    
    def test_returns_default_for_empty_placeholder(self):
        """Should return default for __EMPTY__ placeholder."""
        with patch.dict(os.environ, {'VAR_FLOAT_VAR': '__EMPTY__'}):
            assert get_env_float('FLOAT_VAR', 2.5) == 2.5
    
    def test_returns_default_for_empty_string(self):
        """Should return default for empty string."""
        with patch.dict(os.environ, {'VAR_FLOAT_VAR': ''}):
            assert get_env_float('FLOAT_VAR', 3.14) == 3.14


class TestGetEnvBoolExtended:
    """Extended tests for get_env_bool function."""
    
    def test_returns_false_for_zero_string(self):
        """Should return False for '0' string."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': '0'}):
            assert get_env_bool('BOOL_VAR', True) is False
    
    def test_returns_default_for_other_values(self):
        """Should return default for values that are not true/false."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': 'maybe'}):
            assert get_env_bool('BOOL_VAR', True) is True
            assert get_env_bool('BOOL_VAR', False) is False
    
    def test_returns_default_for_null_placeholder(self):
        """Should return default for __null__ placeholder (lowercase)."""
        with patch.dict(os.environ, {'VAR_BOOL_VAR': '__null__'}):
            assert get_env_bool('BOOL_VAR', True) is True


class TestWriteConfigExtended:
    """Extended tests for write_config function."""
    
    def test_write_config_error_handling(self):
        """Should handle write errors gracefully."""
        # Try to write to a path that should fail
        with patch.dict(os.environ, {}, clear=True):
            # Mock open to raise an exception
            with patch('builtins.open', side_effect=PermissionError("Permission denied")):
                result = write_config(output_path='/impossible/path/config.py', show_masked=False)
                assert result is False
    
    def test_write_config_with_show_masked_false(self):
        """Should not print masked config when show_masked is False."""
        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
            temp_path = f.name
        
        try:
            env = {}
            with patch.dict(os.environ, env, clear=True):
                result = write_config(output_path=temp_path, show_masked=False)
                assert result is True
        finally:
            os.unlink(temp_path)


class TestGenerateConfigContentExtended:
    """Extended tests for generate_config_content function."""
    
    def test_contains_all_config_sections(self):
        """Should contain all expected configuration sections."""
        env = {}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
            
            assert '# GIT CONFIGURATION' in content
            assert '# QBITTORRENT CONFIGURATION' in content
            assert '# SMTP CONFIGURATION' in content
            assert '# PROXY CONFIGURATION' in content
            assert '# CLOUDFLARE BYPASS CONFIGURATION' in content
            assert '# SPIDER CONFIGURATION' in content
            assert '# LOGGING CONFIGURATION' in content
    
    def test_values_from_environment(self):
        """Should use values from environment variables."""
        env = {
            'VAR_QB_URL': 'https://my.qbittorrent.server:9090',
        }
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
            
            assert "QB_URL = 'https://my.qbittorrent.server:9090'" in content

    def test_qb_allow_insecure_http_inferred_from_http_url(self):
        """http:// QB_URL should emit QB_ALLOW_INSECURE_HTTP True unless overridden."""
        env = {'VAR_QB_URL': 'http://192.168.1.10:8080'}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
        assert 'QB_ALLOW_INSECURE_HTTP = True' in content

    def test_qb_allow_insecure_http_inferred_from_mixed_protocol_adhoc_url(self):
        """Scheduled config must permit an explicitly configured HTTP adhoc qB.

        The ReconcileLibrary workflow supplies both URLs to config generation.
        If this inference only inspects the HTTPS primary, the production adhoc
        factory fails validation before it can collect its snapshot.
        """
        env = {
            'VAR_QB_URL': 'https://primary.example:8080',
            'VAR_QB_URL_ADHOC': 'http://adhoc.example:8080',
        }
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content(github_actions_mode=True)

        assert "QB_URL = 'https://primary.example:8080'" in content
        assert "QB_URL_ADHOC = 'http://adhoc.example:8080'" in content
        assert 'QB_ALLOW_INSECURE_HTTP = True' in content

    def test_qb_allow_insecure_http_mixed_protocol_respects_explicit_false(self):
        """An explicit secure-only override remains authoritative.

        This is the causal control: automatic inference must not silently
        weaken an operator's explicit refusal to permit HTTP.
        """
        env = {
            'VAR_QB_URL': 'https://primary.example:8080',
            'VAR_QB_URL_ADHOC': 'http://adhoc.example:8080',
            'VAR_QB_ALLOW_INSECURE_HTTP': 'false',
        }
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content(github_actions_mode=True)

        assert 'QB_ALLOW_INSECURE_HTTP = False' in content

    def test_qb_allow_insecure_http_keeps_https_default_when_adhoc_is_missing(self):
        """An empty optional source must not enable HTTP for a HTTPS-only setup."""
        env = {
            'VAR_QB_URL': 'https://primary.example:8080',
            'VAR_QB_URL_ADHOC': '',
        }
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content(github_actions_mode=True)

        assert 'QB_ALLOW_INSECURE_HTTP = False' in content

    def test_qb_allow_insecure_http_explicit_override(self):
        """VAR_QB_ALLOW_INSECURE_HTTP=false should disable inference for http URL."""
        env = {
            'VAR_QB_URL': 'http://192.168.1.10:8080',
            'VAR_QB_ALLOW_INSECURE_HTTP': 'false',
        }
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
        assert 'QB_ALLOW_INSECURE_HTTP = False' in content

    def test_movie_claim_enabled_from_environment(self):
        env = {'VAR_MOVIE_CLAIM_ENABLED': 'false'}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
        assert "MOVIE_CLAIM_ENABLED = 'false'" in content

    def test_runner_registry_enabled_default_false(self):
        """When VAR_RUNNER_REGISTRY_ENABLED is unset, generated config
        must emit ``RUNNER_REGISTRY_ENABLED = 'false'`` so the runner
        does NOT auto-register on baseline workflows."""
        env: dict = {}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
        assert "RUNNER_REGISTRY_ENABLED = 'false'" in content

    def test_runner_registry_enabled_from_environment(self):
        """Setting VAR_RUNNER_REGISTRY_ENABLED=true at workflow level
        must surface in the generated config so the spider opts into
        the cohort registry path."""
        env = {'VAR_RUNNER_REGISTRY_ENABLED': 'true'}
        with patch.dict(os.environ, env, clear=True):
            content = generate_config_content()
        assert "RUNNER_REGISTRY_ENABLED = 'true'" in content


class TestMaskSensitiveValuesExtended:
    """Extended tests for mask_sensitive_values function."""
    
    def test_masks_double_quoted_password(self):
        """Should mask password in double quotes."""
        content = 'QB_PASSWORD = "my_secret_password"'
        masked = mask_sensitive_values(content)
        assert 'my_secret_password' not in masked
        assert '***MASKED***' in masked
    
    def test_masks_double_quoted_cookie(self):
        """Should mask cookie in double quotes."""
        content = 'JAVDB_SESSION_COOKIE = "session_abc123"'
        masked = mask_sensitive_values(content)
        assert 'session_abc123' not in masked


class TestFormatPythonValueExtended:
    """Extended tests for format_python_value function."""
    
    def test_formats_nested_dict(self):
        """Should format nested dict as JSON."""
        value = {'outer': {'inner': 'value'}}
        result = format_python_value(value)
        assert '"outer"' in result
        assert '"inner"' in result
        assert '"value"' in result
    
    def test_formats_empty_list(self):
        """Should format empty list."""
        result = format_python_value([])
        assert result == '[]'
    
    def test_formats_empty_dict(self):
        """Should format empty dict."""
        result = format_python_value({})
        assert result == '{}'
    
    def test_formats_negative_integer(self):
        """Should format negative integer."""
        result = format_python_value(-42)
        assert result == '-42'
