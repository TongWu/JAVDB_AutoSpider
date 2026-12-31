#!/usr/bin/env python3
"""
Config Generator for JAVDB AutoSpider

Generates config.py from environment variables.
This module can be used by GitHub Actions workflow or run locally.

Usage:
    # In GitHub Actions (reads from VAR_* environment variables)
    python3 -m apps.cli.ops.config_generator

    # With custom output path
    python3 -m apps.cli.ops.config_generator --output /path/to/config.py

    # Dry run (print config without writing)
    python3 -m apps.cli.ops.config_generator --dry-run

    # For GitHub Actions mode (empty GIT_PASSWORD, hardcoded values)
    python3 -m apps.cli.ops.config_generator --github-actions
"""

import os
import re
import ast
import json
import time
import argparse
import http.client
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, List, Tuple, Dict, Optional


# =============================================================================
# Environment Variable Helpers
# =============================================================================

# Placeholder values that represent "empty" (use these in GitHub when you want an empty value)
EMPTY_PLACEHOLDERS = ('__EMPTY__', '__NULL__', 'null', 'none', 'NULL', 'NONE')


def get_env(name: str, default: str = '') -> str:
    """Get environment variable with default value.
    
    Supports VAR_ prefix for GitHub Actions compatibility.
    Use __EMPTY__ or __NULL__ in GitHub Variables/Secrets to represent empty string.
    
    Args:
        name: Environment variable name (without VAR_ prefix)
        default: Default value if not set
    
    Returns:
        Environment variable value or default
    """
    # Try with VAR_ prefix first (GitHub Actions mode)
    val = os.environ.get(f'VAR_{name}', None)
    if val is None:
        # Try without prefix (local/direct mode)
        val = os.environ.get(name, default)
    
    if val in EMPTY_PLACEHOLDERS:
        return ''
    return val or default


def get_env_int(name: str, default: int) -> int:
    """Get environment variable as integer.
    
    Args:
        name: Environment variable name
        default: Default value if not set or invalid
    
    Returns:
        Integer value
    """
    val = get_env(name, str(default))
    if val in EMPTY_PLACEHOLDERS or val == '':
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def get_env_float(name: str, default: float) -> float:
    """Get environment variable as float.
    
    Args:
        name: Environment variable name
        default: Default value if not set or invalid
    
    Returns:
        Float value
    """
    val = get_env(name, str(default))
    if val in EMPTY_PLACEHOLDERS or val == '':
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def get_env_range_min(name: str, default: int) -> int:
    """Get the minimum value from an 'A,B' range environment variable.

    Falls back to interpreting as a single integer when no comma is present.
    """
    val = get_env(name, str(default))
    if val in EMPTY_PLACEHOLDERS or val == '':
        return default
    if ',' in val:
        try:
            return int(val.split(',')[0].strip())
        except (ValueError, TypeError):
            return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def get_env_range_max(name: str, default: int) -> int:
    """Get the maximum value from an 'A,B' range environment variable.

    Falls back to interpreting as a single integer when no comma is present.
    """
    val = get_env(name, str(default))
    if val in EMPTY_PLACEHOLDERS or val == '':
        return default
    if ',' in val:
        try:
            return int(val.split(',')[1].strip())
        except (ValueError, TypeError):
            return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def get_env_bool(name: str, default: bool) -> bool:
    """Get environment variable as boolean.
    
    Args:
        name: Environment variable name
        default: Default value if not set or invalid
    
    Returns:
        Boolean value
    """
    val = get_env(name, str(default)).lower()
    if val in ('__empty__', '__null__'):
        return default
    if val in ('true', '1', 'yes'):
        return True
    elif val in ('false', '0', 'no'):
        return False
    return default


def get_env_json(name: str, default: Any) -> Any:
    """Get environment variable as JSON.
    
    Args:
        name: Environment variable name
        default: Default value if not set or invalid JSON
    
    Returns:
        Parsed JSON value or default
    """
    val = get_env(name, '')
    if val.strip():
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            pass
    return default


def get_env_bool_optional(name: str) -> Optional[bool]:
    """Get environment variable as an optional boolean.

    Returns ``None`` when the variable is unset or empty, which lets callers
    distinguish "not provided" from an explicit true/false override.
    """
    val = os.environ.get(f'VAR_{name}', None)
    if val is None:
        val = os.environ.get(name, None)
    if val is None:
        return None

    lowered = str(val).strip().lower()
    if not lowered or lowered in ('__empty__', '__null__'):
        return None
    if lowered in ('true', '1', 'yes'):
        return True
    if lowered in ('false', '0', 'no'):
        return False
    return None


def resolve_qb_allow_insecure_http(_n: Optional[str], default: bool) -> bool:
    """Resolve QB_ALLOW_INSECURE_HTTP for generated config.

    Explicit ``VAR_QB_ALLOW_INSECURE_HTTP`` / ``QB_ALLOW_INSECURE_HTTP`` wins.
    Otherwise, if either configured qB endpoint is plain ``http://``, default
    to True so CI and LAN Web UI URLs do not fail validation in ``qb_config``.
    """
    explicit = get_env_bool_optional('QB_ALLOW_INSECURE_HTTP')
    if explicit is not None:
        return explicit
    qb_urls = (
        get_env('QB_URL', '').strip(),
        get_env('QB_URL_ADHOC', '').strip(),
    )
    if any(qb_url.lower().startswith('http://') for qb_url in qb_urls):
        return True
    return default


def resolve_proxy_modules(default: Optional[List[str]] = None) -> List[str]:
    """Resolve proxy-enabled modules from JSON config and per-module overrides."""
    default_modules = default or ['spider']
    configured_modules = get_env_json('PROXY_MODULES_JSON', default_modules)
    if not isinstance(configured_modules, list):
        configured_modules = default_modules

    module_env_map = (
        ('spider', 'PROXY_SPIDER_ENABLED'),
        ('qbittorrent', 'PROXY_QBITTORRENT_ENABLED'),
        ('pikpak', 'PROXY_PIKPAK_ENABLED'),
    )

    has_override = False
    resolved_modules: List[str] = []
    for module_name, env_name in module_env_map:
        enabled = get_env_bool_optional(env_name)
        if enabled is not None:
            has_override = True
        else:
            enabled = 'all' in configured_modules or module_name in configured_modules
        if enabled:
            resolved_modules.append(module_name)

    return resolved_modules if has_override else configured_modules


def format_python_value(value: Any) -> str:
    """Format Python value for config.py output.
    
    Args:
        value: Python value to format
    
    Returns:
        String representation for config.py
    """
    if isinstance(value, str):
        return repr(value)
    elif isinstance(value, bool):
        return 'True' if value else 'False'
    elif isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    elif value is None:
        return 'None'
    else:
        return str(value)


# =============================================================================
# Configuration Mapping
# =============================================================================

def get_config_map(github_actions_mode: bool = False) -> List[Tuple[str, str, Callable, Any, str]]:
    """Get the configuration mapping.
    
    Configuration mapping format:
    (config_name, env_name, type_func, default_value, section)
    
    Args:
        github_actions_mode: If True, use GitHub Actions specific values
                            (empty GIT_PASSWORD, hardcoded GIT_BRANCH='main')
    
    Returns:
        List of configuration tuples
    """
    if github_actions_mode:
        # GitHub Actions mode: GIT_PASSWORD is empty (scripts don't commit, workflow handles it)
        git_config = [
            ('GIT_USERNAME', None, lambda n, d: 'github-actions', 'github-actions', 'GIT CONFIGURATION'),
            ('GIT_PASSWORD', None, lambda n, d: '', '', 'GIT CONFIGURATION'),  # Empty - no script commits
            ('GIT_REPO_URL', 'GIT_REPO_URL', get_env, 'https://github.com/user/repo.git', 'GIT CONFIGURATION'),
            ('GIT_BRANCH', 'GIT_BRANCH', get_env, 'main', 'GIT CONFIGURATION'),  # Read from env or default to main
        ]
    else:
        # Local/pipeline mode: use environment variables
        git_config = [
            ('GIT_USERNAME', 'GIT_USERNAME', get_env, 'github-actions', 'GIT CONFIGURATION'),
            ('GIT_PASSWORD', 'GIT_PASSWORD', get_env, '', 'GIT CONFIGURATION'),
            ('GIT_REPO_URL', 'GIT_REPO_URL', get_env, 'https://github.com/user/repo.git', 'GIT CONFIGURATION'),
            ('GIT_BRANCH', 'GIT_BRANCH', get_env, 'main', 'GIT CONFIGURATION'),
        ]
    
    reports_dir = get_env('REPORTS_DIR', 'reports')

    return git_config + [
        # qBittorrent Configuration
        ('QB_URL', 'QB_URL', get_env, 'https://localhost:8080', 'QBITTORRENT CONFIGURATION'),
        ('QB_ALLOW_INSECURE_HTTP', None, resolve_qb_allow_insecure_http, False, 'QBITTORRENT CONFIGURATION'),
        ('QB_VERIFY_TLS', 'QB_VERIFY_TLS', get_env_bool, True, 'QBITTORRENT CONFIGURATION'),
        ('QB_USERNAME', 'QB_USERNAME', get_env, 'admin', 'QBITTORRENT CONFIGURATION'),
        ('QB_PASSWORD', 'QB_PASSWORD', get_env, '', 'QBITTORRENT CONFIGURATION'),
        ('TORRENT_CATEGORY', 'TORRENT_CATEGORY', get_env, 'Daily Ingestion', 'QBITTORRENT CONFIGURATION'),
        ('TORRENT_CATEGORY_ADHOC', 'TORRENT_CATEGORY_ADHOC', get_env, 'Ad Hoc', 'QBITTORRENT CONFIGURATION'),
        # Adhoc qBittorrent instance (optional — empty means disabled)
        ('QB_URL_ADHOC', 'QB_URL_ADHOC', get_env, '', 'QBITTORRENT CONFIGURATION'),
        ('QB_USERNAME_ADHOC', 'QB_USERNAME_ADHOC', get_env, '', 'QBITTORRENT CONFIGURATION'),
        ('QB_PASSWORD_ADHOC', 'QB_PASSWORD_ADHOC', get_env, '', 'QBITTORRENT CONFIGURATION'),
        ('TORRENT_SAVE_PATH', 'TORRENT_SAVE_PATH', get_env, '', 'QBITTORRENT CONFIGURATION'),
        ('AUTO_START', 'AUTO_START', get_env_bool, True, 'QBITTORRENT CONFIGURATION'),
        ('SKIP_CHECKING', 'SKIP_CHECKING', get_env_bool, False, 'QBITTORRENT CONFIGURATION'),
        ('REQUEST_TIMEOUT', 'REQUEST_TIMEOUT', get_env_int, 30, 'QBITTORRENT CONFIGURATION'),
        ('DELAY_BETWEEN_ADDITIONS', 'DELAY_BETWEEN_ADDITIONS', get_env_int, 1, 'QBITTORRENT CONFIGURATION'),
        # SMTP Configuration
        ('SMTP_SERVER', 'SMTP_SERVER', get_env, 'smtp.gmail.com', 'SMTP CONFIGURATION'),
        ('SMTP_PORT', 'SMTP_PORT', get_env_int, 587, 'SMTP CONFIGURATION'),
        ('SMTP_USER', 'SMTP_USER', get_env, '', 'SMTP CONFIGURATION'),
        ('SMTP_PASSWORD', 'SMTP_PASSWORD', get_env, '', 'SMTP CONFIGURATION'),
        ('EMAIL_FROM', 'EMAIL_FROM', get_env, '', 'SMTP CONFIGURATION'),
        ('EMAIL_TO', 'EMAIL_TO', get_env, '', 'SMTP CONFIGURATION'),
        # Notification backends (ADR-039 pluggable notify platform). Defaults to
        # email-only so existing deployments are unchanged; add 'telegram' to
        # NOTIFY_BACKENDS_JSON and set the TELEGRAM_* values to enable Telegram.
        ('NOTIFY_BACKENDS', 'NOTIFY_BACKENDS_JSON', get_env_json, ['email'], 'NOTIFICATION BACKENDS'),
        ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_BOT_TOKEN', get_env, '', 'NOTIFICATION BACKENDS'),
        ('TELEGRAM_CHAT_ID', 'TELEGRAM_CHAT_ID', get_env, '', 'NOTIFICATION BACKENDS'),
        # Magnet sources / indexers (ADR-054 WS3). Defaults to empty so
        # aggregation is feature-off unless the operator explicitly opts in.
        ('MAGNET_SOURCES', 'MAGNET_SOURCES_JSON', get_env_json, [], 'MAGNET SOURCES / INDEXERS'),
        ('JAVBUS_BASE_URL', 'JAVBUS_BASE_URL', get_env, 'https://www.javbus.com', 'MAGNET SOURCES / INDEXERS'),
        ('SUKEBEI_BASE_URL', 'SUKEBEI_BASE_URL', get_env, 'https://sukebei.nyaa.si', 'MAGNET SOURCES / INDEXERS'),
        ('MAGNET_SOURCES_USE_PROXY', 'MAGNET_SOURCES_USE_PROXY', get_env_bool, True, 'MAGNET SOURCES / INDEXERS'),
        ('MAGNET_SOURCE_TIMEOUT_SECONDS', 'MAGNET_SOURCE_TIMEOUT_SECONDS', get_env_float, 10.0, 'MAGNET SOURCES / INDEXERS'),
        # Proxy Configuration
        ('PROXY_MODE', 'PROXY_MODE', get_env, 'pool', 'PROXY CONFIGURATION'),
        ('PROXY_POOL', 'PROXY_POOL_JSON', get_env_json, [], 'PROXY CONFIGURATION'),
        ('PROXY_POOL_MAX_FAILURES', 'PROXY_POOL_MAX_FAILURES', get_env_int, 3, 'PROXY CONFIGURATION'),
        ('PROXY_HTTP', None, lambda n, d: None, None, 'PROXY CONFIGURATION'),  # Hardcoded None
        ('PROXY_HTTPS', None, lambda n, d: None, None, 'PROXY CONFIGURATION'),  # Hardcoded None
        (
            'PROXY_MODULES',
            None,
            lambda _n, default: resolve_proxy_modules(default),
            ['spider'],
            'PROXY CONFIGURATION',
        ),
        ('LOGIN_PROXY_NAME', 'LOGIN_PROXY_NAME', get_env, '', 'PROXY CONFIGURATION'),
        ('SHARE_LOGIN_SESSION', 'SHARE_LOGIN_SESSION', get_env_bool, True, 'JAVDB LOGIN CONFIGURATION'),
        # Login retry / verification
        ('LOGIN_ATTEMPTS_PER_PROXY_LIMIT', 'LOGIN_ATTEMPTS_PER_PROXY_LIMIT', get_env_int, 6, 'JAVDB LOGIN CONFIGURATION'),
        ('LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH', 'LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH', get_env_int, 3, 'JAVDB LOGIN CONFIGURATION'),
        (
            'LOGIN_VERIFICATION_URLS',
            'LOGIN_VERIFICATION_URLS_JSON',
            get_env_json,
            ['/users/want_watch_videos'],
            'JAVDB LOGIN CONFIGURATION',
        ),
        # Cloudflare Bypass Configuration
        ('CF_BYPASS_SERVICE_PORT', 'CF_BYPASS_SERVICE_PORT', get_env_int, 8000, 'CLOUDFLARE BYPASS CONFIGURATION'),
        ('CF_BYPASS_ENABLED', 'CF_BYPASS_ENABLED', get_env_bool, True, 'CLOUDFLARE BYPASS CONFIGURATION'),
        ('CF_BYPASS_VIA_PROXY', 'CF_BYPASS_VIA_PROXY', get_env_bool, False, 'CLOUDFLARE BYPASS CONFIGURATION'),
        ('CF_BYPASS_PORT_MAP', 'CF_BYPASS_PORT_MAP_JSON', get_env_json, {}, 'CLOUDFLARE BYPASS CONFIGURATION'),
        # Spider Configuration
        # Fall back to legacy START_PAGE / END_PAGE env vars for backward compatibility
        ('PAGE_START', 'PAGE_START', get_env_int, get_env_int('START_PAGE', 1), 'SPIDER CONFIGURATION'),
        ('PAGE_END', 'PAGE_END', get_env_int, get_env_int('END_PAGE', 10), 'SPIDER CONFIGURATION'),
        # ADR-057: dynamic page scan — PAGE_END is a floor, not a ceiling.
        ('PAGE_SCAN_DYNAMIC', 'PAGE_SCAN_DYNAMIC', get_env_bool, True, 'SPIDER CONFIGURATION'),
        ('PAGE_SCAN_MAX', 'PAGE_SCAN_MAX', get_env_int, 30, 'SPIDER CONFIGURATION'),
        ('PAGE_SCAN_STOP_AFTER', 'PAGE_SCAN_STOP_AFTER', get_env_int, 2, 'SPIDER CONFIGURATION'),
        ('PHASE2_MIN_RATE', 'PHASE2_MIN_RATE', get_env_float, 4.0, 'SPIDER CONFIGURATION'),
        ('PHASE2_MIN_COMMENTS', 'PHASE2_MIN_COMMENTS', get_env_int, 85, 'SPIDER CONFIGURATION'),
        (
            'DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST',
            'DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST_JSON',
            get_env_json,
            ['western_studio_date'],
            'SPIDER CONFIGURATION',
        ),
        ('BASE_URL', 'BASE_URL', get_env, 'https://javdb.com', 'SPIDER CONFIGURATION'),
        ('SENTINEL_CANARY_INDEX_URL', 'SENTINEL_CANARY_INDEX_URL', get_env, 'https://javdb.com/', 'ADR-035 SITE-CONTRACT SENTINEL'),
        ('SENTINEL_CANARY_ANCHORS', 'SENTINEL_CANARY_ANCHORS_JSON', get_env_json, [], 'ADR-035 SITE-CONTRACT SENTINEL'),
        # JavDB Login Configuration
        ('JAVDB_USERNAME', 'JAVDB_USERNAME', get_env, '', 'JAVDB LOGIN CONFIGURATION'),
        ('JAVDB_PASSWORD', 'JAVDB_PASSWORD', get_env, '', 'JAVDB LOGIN CONFIGURATION'),
        ('JAVDB_SESSION_COOKIE', 'JAVDB_SESSION_COOKIE', get_env, '', 'JAVDB LOGIN CONFIGURATION'),
        # GPT API Configuration (optional - for automatic captcha solving during login)
        ('GPT_API_URL', 'GPT_API_URL', get_env, '', 'JAVDB LOGIN CONFIGURATION'),
        ('GPT_API_KEY', 'GPT_API_KEY', get_env, '', 'JAVDB LOGIN CONFIGURATION'),
        # Captcha-solving model tuning (override via VAR_CAPTCHA_MODEL etc.).
        # Defaults must mirror javdb/spider/auth/login.py. OpenAI-endpoint users
        # who cannot serve qwen-vl-ocr should set VAR_CAPTCHA_MODEL=gpt-4o.
        ('CAPTCHA_MODEL', 'CAPTCHA_MODEL', get_env, 'qwen-vl-ocr', 'JAVDB LOGIN CONFIGURATION'),
        ('CAPTCHA_MAX_TOKENS', 'CAPTCHA_MAX_TOKENS', get_env_int, 2000, 'JAVDB LOGIN CONFIGURATION'),
        ('LOGIN_MAX_RETRIES', 'LOGIN_MAX_RETRIES', get_env_int, 8, 'JAVDB LOGIN CONFIGURATION'),
        # AI operations diagnosis assistant (ADR-026)
        ('OPS_DIAGNOSIS_AI_ENABLED', 'OPS_DIAGNOSIS_AI_ENABLED', get_env_bool, False, 'AI OPERATIONS DIAGNOSIS'),
        ('OPS_DIAGNOSIS_API_URL', 'OPS_DIAGNOSIS_API_URL', get_env, '', 'AI OPERATIONS DIAGNOSIS'),
        ('OPS_DIAGNOSIS_API_KEY', 'OPS_DIAGNOSIS_API_KEY', get_env, '', 'AI OPERATIONS DIAGNOSIS'),
        ('OPS_DIAGNOSIS_MODEL', 'OPS_DIAGNOSIS_MODEL', get_env, 'deterministic-fallback-v1', 'AI OPERATIONS DIAGNOSIS'),
        ('OPS_DIAGNOSIS_MAX_LOG_SNIPPETS', 'OPS_DIAGNOSIS_MAX_LOG_SNIPPETS', get_env_int, 20, 'AI OPERATIONS DIAGNOSIS'),
        # Request Timing Configuration
        ('MOVIE_SLEEP_MIN', 'MOVIE_SLEEP', get_env_range_min, None, 'REQUEST TIMING CONFIGURATION'),
        ('MOVIE_SLEEP_MAX', 'MOVIE_SLEEP', get_env_range_max, None, 'REQUEST TIMING CONFIGURATION'),
        # Logging Configuration
        ('LOG_LEVEL', 'LOG_LEVEL', get_env, 'INFO', 'LOGGING CONFIGURATION'),
        ('SPIDER_LOG_FILE', 'SPIDER_LOG_FILE', get_env, 'logs/spider.log', 'LOGGING CONFIGURATION'),
        ('UPLOADER_LOG_FILE', 'UPLOADER_LOG_FILE', get_env, 'logs/qb_uploader.log', 'LOGGING CONFIGURATION'),
        ('PIPELINE_LOG_FILE', 'PIPELINE_LOG_FILE', get_env, 'logs/pipeline.log', 'LOGGING CONFIGURATION'),
        ('EMAIL_NOTIFICATION_LOG_FILE', 'EMAIL_NOTIFICATION_LOG_FILE', get_env, 'logs/email_notification.log', 'LOGGING CONFIGURATION'),
        # Parsing Configuration
        ('IGNORE_RELEASE_DATE_FILTER', 'IGNORE_RELEASE_DATE_FILTER', get_env_bool, False, 'PARSING CONFIGURATION'),
        ('INCLUDE_DOWNLOADED_IN_REPORT', 'INCLUDE_DOWNLOADED_IN_REPORT', get_env_bool, False, 'PARSING CONFIGURATION'),
        # File Paths
        ('REPORTS_DIR', 'REPORTS_DIR', get_env, 'reports', 'FILE PATHS'),
        ('DAILY_REPORT_DIR', 'DAILY_REPORT_DIR', get_env, os.path.join(reports_dir, 'DailyReport'), 'FILE PATHS'),
        ('AD_HOC_DIR', 'AD_HOC_DIR', get_env, os.path.join(reports_dir, 'AdHoc'), 'FILE PATHS'),
        ('PARSED_MOVIES_CSV', 'PARSED_MOVIES_CSV', get_env, 'parsed_movies_history.csv', 'FILE PATHS'),
        ('HISTORY_DB_PATH', 'HISTORY_DB_PATH', get_env, os.path.join(reports_dir, 'history.db'), 'FILE PATHS'),
        ('REPORTS_DB_PATH', 'REPORTS_DB_PATH', get_env, os.path.join(reports_dir, 'reports.db'), 'FILE PATHS'),
        ('OPERATIONS_DB_PATH', 'OPERATIONS_DB_PATH', get_env, os.path.join(reports_dir, 'operations.db'), 'FILE PATHS'),
        # PikPak Configuration
        ('PIKPAK_EMAIL', 'PIKPAK_EMAIL', get_env, '', 'PIKPAK CONFIGURATION'),
        ('PIKPAK_PASSWORD', 'PIKPAK_PASSWORD', get_env, '', 'PIKPAK CONFIGURATION'),
        ('PIKPAK_LOG_FILE', 'PIKPAK_LOG_FILE', get_env, 'logs/pikpak_bridge.log', 'PIKPAK CONFIGURATION'),
        ('PIKPAK_REQUEST_DELAY', 'PIKPAK_REQUEST_DELAY', get_env_int, 2, 'PIKPAK CONFIGURATION'),
        ('PIKPAK_ROOT_FOLDER', 'PIKPAK_ROOT_FOLDER', get_env, '/Javdb_AutoSpider', 'PIKPAK CONFIGURATION'),
        ('LTX_ED2K_ENABLED', 'LTX_ED2K_ENABLED', get_env_bool, False, 'PIKPAK CONFIGURATION'),
        # aMule Configuration
        ('AMULE_API_URL', 'AMULE_API_URL', get_env, '', 'AMULE CONFIGURATION'),
        ('AMULE_API_PASSWORD', 'AMULE_API_PASSWORD', get_env, '', 'AMULE CONFIGURATION'),
        # qBittorrent File Filter Configuration
        ('QB_FILE_FILTER_MIN_SIZE_MB', 'QB_FILE_FILTER_MIN_SIZE_MB', get_env_int, 100, 'QBITTORRENT FILE FILTER CONFIGURATION'),
        ('QB_FILE_FILTER_LOG_FILE', 'QB_FILE_FILTER_LOG_FILE', get_env, 'logs/qb_file_filter.log', 'QBITTORRENT FILE FILTER CONFIGURATION'),
        # Torrent Quality Evidence
        ('TORRENT_QUALITY_EVIDENCE_ENABLED', 'TORRENT_QUALITY_EVIDENCE_ENABLED', get_env_bool, False, 'TORRENT QUALITY EVIDENCE'),
        ('TORRENT_QUALITY_POLICY_MODE', 'TORRENT_QUALITY_POLICY_MODE', get_env, 'shadow', 'TORRENT QUALITY EVIDENCE'),
        ('TORRENT_QUALITY_CATEGORIES', 'TORRENT_QUALITY_CATEGORIES', get_env, '', 'TORRENT QUALITY EVIDENCE'),
        ('QUALITY_PROBE_ENABLED', 'QUALITY_PROBE_ENABLED', get_env_bool, False, 'TORRENT QUALITY EVIDENCE'),
        ('QUALITY_PROBE_QB_URL', 'QUALITY_PROBE_QB_URL', get_env, '', 'TORRENT QUALITY EVIDENCE'),
        ('QUALITY_PROBE_QB_USERNAME', 'QUALITY_PROBE_QB_USERNAME', get_env, '', 'TORRENT QUALITY EVIDENCE'),
        ('QUALITY_PROBE_QB_PASSWORD', 'QUALITY_PROBE_QB_PASSWORD', get_env, '', 'TORRENT QUALITY EVIDENCE'),
        ('QUALITY_PROBE_TOPK', 'QUALITY_PROBE_TOPK', get_env_int, 2, 'TORRENT QUALITY EVIDENCE'),
        ('QUALITY_PROBE_GLOBAL_CAP', 'QUALITY_PROBE_GLOBAL_CAP', get_env_int, 50, 'TORRENT QUALITY EVIDENCE'),
        # Rclone Configuration
        ('RCLONE_CONFIG_BASE64', 'RCLONE_CONFIG_BASE64', get_env, '', 'RCLONE CONFIGURATION'),
        ('RCLONE_FOLDER_PATH', 'RCLONE_FOLDER_PATH', get_env, 'gdrive:', 'RCLONE CONFIGURATION'),
        # Storage Mode
        ('STORAGE_MODE', 'STORAGE_MODE', get_env, 'duo', 'STORAGE MODE'),
        # D1 / Cloudflare Configuration
        # STORAGE_BACKEND selects which DB layer db.py talks to:
        #   'sqlite' (default) → local LFS-backed SQLite only
        #   'd1'                → Cloudflare D1 only (requires D1_*_DB_ID + CF creds)
        #   'dual'              → write to both, read from D1 (parallel-test phase)
        ('STORAGE_BACKEND', 'STORAGE_BACKEND', get_env, 'sqlite', 'D1 / CLOUDFLARE CONFIGURATION'),
        ('CLOUDFLARE_ACCOUNT_ID', 'CLOUDFLARE_ACCOUNT_ID', get_env, '', 'D1 / CLOUDFLARE CONFIGURATION'),
        ('CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_API_TOKEN', get_env, '', 'D1 / CLOUDFLARE CONFIGURATION'),
        ('D1_HISTORY_DB_ID', 'D1_HISTORY_DB_ID', get_env, '', 'D1 / CLOUDFLARE CONFIGURATION'),
        ('D1_REPORTS_DB_ID', 'D1_REPORTS_DB_ID', get_env, '', 'D1 / CLOUDFLARE CONFIGURATION'),
        ('D1_OPERATIONS_DB_ID', 'D1_OPERATIONS_DB_ID', get_env, '', 'D1 / CLOUDFLARE CONFIGURATION'),
        # Proxy Coordinator (Cloudflare DO) — both empty means "disabled, use
        # local throttling only".  Enable by setting both via GH Variables /
        # Secrets after deploying the Worker from
        # https://github.com/TongWu/JAVDB_AutoSpider_Proxycoordinator
        # (see docs/PROXY_COORDINATOR_DEPLOY.md for the full walkthrough).
        ('PROXY_COORDINATOR_URL', 'PROXY_COORDINATOR_URL', get_env, '', 'D1 / CLOUDFLARE CONFIGURATION'),
        ('PROXY_COORDINATOR_TOKEN', 'PROXY_COORDINATOR_TOKEN', get_env, '', 'D1 / CLOUDFLARE CONFIGURATION'),
        ('MOVIE_CLAIM_ENABLED', 'MOVIE_CLAIM_ENABLED', get_env, 'auto', 'MOVIE CLAIM CONFIGURATION'),
        # Runner registry (P2-E singleton ``RunnerRegistry`` Durable
        # Object).  When enabled the spider POSTs /register at startup,
        # heartbeats every 60 s, and unregisters at exit; the registry
        # response drives MovieClaim's ``auto`` mount/unmount decisions
        # and PROXY_POOL_JSON drift detection across concurrent runs.
        # Default 'false' to preserve historic single-runner behaviour
        # (the spider runs invisible to peers).  Set the GitHub
        # Variable RUNNER_REGISTRY_ENABLED=true to opt every ingestion
        # workflow into the cohort signalling.
        ('RUNNER_REGISTRY_ENABLED', 'RUNNER_REGISTRY_ENABLED', get_env, 'false', 'RUNNER REGISTRY CONFIGURATION'),
        # Dedup Configuration
        ('RCLONE_INVENTORY_CSV', 'RCLONE_INVENTORY_CSV', get_env, 'rclone_inventory.csv', 'DEDUP CONFIGURATION'),
        ('DEDUP_CSV', 'DEDUP_CSV', get_env, 'dedup.csv', 'DEDUP CONFIGURATION'),
        ('DEDUP_DIR', 'DEDUP_DIR', get_env, 'reports/Dedup', 'DEDUP CONFIGURATION'),
        ('DEDUP_LOG_FILE', 'DEDUP_LOG_FILE', get_env, 'logs/rclone_dedup.log', 'DEDUP CONFIGURATION'),
        # API Console / Backend Service Configuration
        # These fields are registered here so /api/config/meta knows their types
        # and load_runtime_config() can surface them in GET /api/config responses.
        # Adding them to CONFIG_MAP is now SAFE because run_config_generator() is
        # no longer called from the API write paths (update_config_payload /
        # set_javdb_session_cookie) — config.py is never auto-rewritten by API
        # calls, so these entries cannot cascade-delete user fields.
        ('INGESTION_MODE', 'INGESTION_MODE', get_env, 'local', 'API CONSOLE / BACKEND'),
        ('API_SECRET_KEY', 'API_SECRET_KEY', get_env, '', 'API CONSOLE / BACKEND'),
        ('ADMIN_USERNAME', 'ADMIN_USERNAME', get_env, 'admin', 'API CONSOLE / BACKEND'),
        ('ADMIN_PASSWORD', 'ADMIN_PASSWORD', get_env, 'changeme', 'API CONSOLE / BACKEND'),
        ('ADMIN_PASSWORD_HASH', 'ADMIN_PASSWORD_HASH', get_env, '', 'API CONSOLE / BACKEND'),
        ('READONLY_USERNAME', 'READONLY_USERNAME', get_env, 'readonly', 'API CONSOLE / BACKEND'),
        ('READONLY_PASSWORD', 'READONLY_PASSWORD', get_env, '', 'API CONSOLE / BACKEND'),
        ('READONLY_PASSWORD_HASH', 'READONLY_PASSWORD_HASH', get_env, '', 'API CONSOLE / BACKEND'),
        ('GH_ACTIONS_TIER', 'GH_ACTIONS_TIER', get_env, 'none', 'API CONSOLE / BACKEND'),
        ('GH_ACTIONS_REPO', 'GH_ACTIONS_REPO', get_env, '', 'API CONSOLE / BACKEND'),
        ('GH_ACTIONS_TOKEN', 'GH_ACTIONS_TOKEN', get_env, '', 'API CONSOLE / BACKEND'),
        ('COOKIE_SECURE', 'COOKIE_SECURE', get_env_bool, True, 'API CONSOLE / BACKEND'),
        # ADR-033 Phase 3: media servers for the consumption pass (--pass all).
        # Supplied as a JSON-encoded secret MEDIA_SERVERS_JSON (list of
        # {type,instance,base_url,token,libraries?}); tokens are inline because
        # config.py is encrypted at rest as config.py.enc.
        ('MEDIA_SERVERS', 'MEDIA_SERVERS_JSON', get_env_json, [], 'MEDIA SERVERS CONFIGURATION'),
    ]


# =============================================================================
# Proxy Pool (ADR-065)
# =============================================================================

class ProxyPoolError(RuntimeError):
    """The proxy pool could not be loaded. The message never contains a URL."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the Authorization header to the redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_proxy_pool(url: str, token: str) -> List[Dict[str, str]]:
    """Fetch the proxy roster from the Proxy Coordinator.

    Args:
        url: Coordinator base URL
        token: Coordinator token

    Returns:
        ``{name, http, https}`` entries in roster order

    Raises:
        ProxyPoolError: If the roster is unreachable, invalid or empty
    """
    try:
        parts = urllib.parse.urlsplit(url)
        # The token and the proxy passwords must not cross a network in clear text.
        if parts.scheme != 'https' and not (
            parts.scheme == 'http' and parts.hostname in ('localhost', '127.0.0.1', '::1')
        ):
            raise ProxyPoolError('PROXY_COORDINATOR_URL must start with https://')
        request = urllib.request.Request(
            url.rstrip('/') + '/proxy_pool',
            headers={
                'Authorization': f'Bearer {token}',
                # Cloudflare blocks the default Python-urllib agent.
                'User-Agent': 'javdb-do-client/1.0',
            },
        )
    except ValueError:
        raise ProxyPoolError('PROXY_COORDINATOR_URL is not a valid URL') from None

    opener = urllib.request.build_opener(_NoRedirect)
    for attempt in range(3):
        if attempt:
            time.sleep(attempt)
        try:
            with opener.open(request, timeout=10) as response:
                body = response.read()
            break
        except urllib.error.HTTPError as e:
            reason = f'the coordinator answered HTTP {e.code}'
            if e.code != 429 and e.code < 500:
                raise ProxyPoolError(reason) from None
        except (OSError, http.client.HTTPException) as e:
            reason = f'the coordinator is unreachable ({type(e).__name__})'
        except ValueError:
            # The exception text of http.client quotes the token.
            raise ProxyPoolError(
                'PROXY_COORDINATOR_URL or PROXY_COORDINATOR_TOKEN has an invalid format'
            ) from None
    else:
        raise ProxyPoolError(f'{reason} after 3 attempts')

    try:
        pool = [
            {'name': p['name'], 'http': p['http'], 'https': p.get('https') or p['http']}
            for p in json.loads(body)['proxies']
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        pool = None
    if pool is None or not all(isinstance(v, str) and v for p in pool for v in p.values()):
        raise ProxyPoolError('the coordinator sent an invalid roster')
    if not pool:
        raise ProxyPoolError(
            'the coordinator roster is empty. Add proxies to it, or set '
            'PROXY_POOL_JSON to [] to run without proxies'
        )
    return pool


def _load_proxy_pool() -> list:
    raw = get_env('PROXY_POOL_JSON').strip()
    if raw:
        try:
            pool = json.loads(raw)
        except ValueError:
            pool = None
        if not isinstance(pool, list):
            raise ProxyPoolError('PROXY_POOL_JSON is not a valid JSON list')
        print(f'Proxy pool: {len(pool)} proxies from PROXY_POOL_JSON')
        return pool

    url = get_env('PROXY_COORDINATOR_URL').strip()
    if not url:
        print('::warning::No proxy pool: neither PROXY_POOL_JSON nor PROXY_COORDINATOR_URL is set')
        return []
    token = get_env('PROXY_COORDINATOR_TOKEN').strip()
    if not token:
        raise ProxyPoolError('PROXY_COORDINATOR_TOKEN is not set')
    pool = fetch_proxy_pool(url, token)
    print(f'Proxy pool: {len(pool)} proxies from the coordinator roster')
    return pool


def resolve_proxy_pool(mode: str) -> list:
    """Return the proxy pool: PROXY_POOL_JSON if set, else the coordinator roster.

    Args:
        mode: 'required' raises ProxyPoolError on failure; 'optional' warns and
            returns an empty pool, for cleanup jobs that must still run. A run
            with its proxy switches off is always treated as 'optional'
    """
    try:
        return _load_proxy_pool()
    except ProxyPoolError as e:
        # An empty PROXY_MODULES_JSON is not enough: --use-proxy overrides it.
        proxy_off = (get_env_bool_optional('PROXY_SPIDER_ENABLED') is False
                     and not resolve_proxy_modules())
        if mode == 'required' and not proxy_off:
            print(f'::error::Cannot load the proxy pool: {e}')
            raise
        print(f'::warning::Continuing without proxies: {e}')
        return []


def emit_proxy_masks(pool: list) -> None:
    """Hide proxy URLs, hosts and passwords in the log of the current GitHub job.

    Values from a repository secret are hidden by GitHub; values from the
    roster are not, and masks do not carry over to other jobs.

    GitHub drops a job output that contains a masked value. A password or a
    host name without a dot could match a branch name, a timestamp or "true",
    so they are only hidden as part of a URL.
    """
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        return
    values: Dict[str, None] = {}  # ordered set
    for proxy in pool:
        for scheme in ('http', 'https'):
            url = proxy.get(scheme) if isinstance(proxy, dict) else None
            if not isinstance(url, str) or not url:
                continue
            values[url] = None
            try:
                parts = urllib.parse.urlsplit(url if '://' in url else f'//{url}')
            except ValueError:
                continue
            # ``hostname`` is lower-cased, but masks are case-sensitive.
            host = parts.netloc.rpartition('@')[2].partition(':')[0]
            if host.startswith('['):
                host = ''
            for value in (host, parts.hostname):
                if value and ('.' in value or ':' in value):
                    values[value] = None
            for value in (parts.password, urllib.parse.unquote(parts.password or '')):
                if value:
                    values[f':{value}@'] = None
    for value in values:
        # GitHub masks every line of a value on its own, and a line can match an output.
        if '\n' in value or '\r' in value:
            continue
        escaped = value.replace('%', '%25')
        print(f'::add-mask::{escaped}')


def read_proxy_pool(config_path: str) -> list:
    """Return PROXY_POOL from a generated config.py without running the file."""
    with open(config_path, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == 'PROXY_POOL':
            return ast.literal_eval(node.value)
    return []


# =============================================================================
# Config Generation
# =============================================================================

def generate_config_content(github_actions_mode: bool = False,
                            proxy_pool: Optional[list] = None) -> str:
    """Generate config.py content from environment variables.
    
    Args:
        github_actions_mode: If True, use GitHub Actions specific values
        proxy_pool: If given, use it as PROXY_POOL instead of PROXY_POOL_JSON
    
    Returns:
        Config file content as string
    """
    config_map = get_config_map(github_actions_mode)
    
    # Group configs by section
    sections: Dict[str, List[Tuple[str, Any]]] = {}
    for config_name, env_name, type_func, default, section in config_map:
        if section not in sections:
            sections[section] = []
        # Get value from environment or use default
        if env_name:
            value = type_func(env_name, default)
        else:
            value = type_func(None, default) if callable(type_func) else default
        if config_name == 'CF_BYPASS_PORT_MAP' and not isinstance(value, dict):
            value = {}
        if config_name == 'PROXY_POOL' and proxy_pool is not None:
            value = proxy_pool
        sections[section].append((config_name, value))
    
    # Build config file content
    if github_actions_mode:
        config_lines = [
            '# JavDB Auto Spider - Unified Configuration File',
            '# Auto-generated by GitHub Actions from repository variables',
            '# Note: GIT_PASSWORD is empty - commits are handled by workflow, not scripts',
            '',
        ]
    else:
        config_lines = [
            '# JavDB Auto Spider - Unified Configuration File',
            '# Auto-generated from environment variables',
            '',
        ]
    
    for section_name, configs in sections.items():
        config_lines.append('# ' + '=' * 75)
        config_lines.append(f'# {section_name}')
        config_lines.append('# ' + '=' * 75)
        config_lines.append('')
        
        for config_name, value in configs:
            formatted_value = format_python_value(value)
            config_lines.append(f'{config_name} = {formatted_value}')
        
        config_lines.append('')
    
    return '\n'.join(config_lines)


def mask_sensitive_values(content: str) -> str:
    """Mask sensitive values in config content for safe display.
    
    Args:
        content: Config file content
    
    Returns:
        Content with masked sensitive values
    """
    masked = content
    # Mask passwords - use \s* instead of .* to avoid greedy matching across fields
    masked = re.sub(r"(PASSWORD\s*=\s*')[^']*(')", r"\1***MASKED***\2", masked)
    masked = re.sub(r'(PASSWORD\s*=\s*")[^"]*(")', r"\1***MASKED***\2", masked)
    # Mask generic API keys such as OPS_DIAGNOSIS_API_KEY.
    masked = re.sub(r"([A-Z0-9_]*API_KEY\s*=\s*')[^']*(')", r"\1***MASKED***\2", masked)
    masked = re.sub(r'([A-Z0-9_]*API_KEY\s*=\s*")[^"]*(")', r"\1***MASKED***\2", masked)
    # Mask service tokens such as TELEGRAM_BOT_TOKEN. The leading '_' keeps this
    # from matching a bare ``TOKEN = 'ghp_...'`` (handled by the ghp_ rule below).
    masked = re.sub(r"([A-Z0-9_]*_TOKEN\s*=\s*')[^']*(')", r"\1***MASKED***\2", masked)
    masked = re.sub(r'([A-Z0-9_]*_TOKEN\s*=\s*")[^"]*(")', r"\1***MASKED***\2", masked)
    # Mask GitHub tokens
    masked = re.sub(r"(ghp_)[a-zA-Z0-9]+", r"\1***MASKED***", masked)
    # Mask cookies - use \s* instead of .* to avoid greedy matching
    masked = re.sub(r"(COOKIE\s*=\s*')[^']*(')", r"\1***MASKED***\2", masked)
    masked = re.sub(r'(COOKIE\s*=\s*")[^"]*(")', r"\1***MASKED***\2", masked)
    # Mask proxy pool (may contain IPs and passwords)
    masked = re.sub(r"(PROXY_POOL\s*=\s*\[)[^\]]*(\])", r"\1***MASKED***\2", masked)
    # Mask CF bypass port map (may expose internal topology)
    masked = re.sub(r"(CF_BYPASS_PORT_MAP\s*=\s*)\{[^}]*\}", r"\1***MASKED***", masked)
    # Mask media-server API tokens in MEDIA_SERVERS dicts (single- or double-quoted).
    masked = re.sub(r"('token'\s*:\s*')[^']*(')", r"\1***MASKED***\2", masked)
    masked = re.sub(r'("token"\s*:\s*")[^"]*(")', r'\1***MASKED***\2', masked)
    return masked


def write_config(output_path: str = 'config.py', github_actions_mode: bool = False, 
                 dry_run: bool = False, show_masked: bool = True,
                 proxy_pool_mode: Optional[str] = None) -> bool:
    """Write config.py file.
    
    Args:
        output_path: Path to output config file
        github_actions_mode: If True, use GitHub Actions specific values
        dry_run: If True, only print config without writing
        show_masked: If True, print masked config content
        proxy_pool_mode: See resolve_proxy_pool; None reads PROXY_POOL_JSON only
    
    Returns:
        True if successful, False otherwise
    """
    try:
        proxy_pool = resolve_proxy_pool(proxy_pool_mode) if proxy_pool_mode else None
        if proxy_pool:
            emit_proxy_masks(proxy_pool)
        config_content = generate_config_content(github_actions_mode, proxy_pool)
        
        if not dry_run:
            with open(output_path, 'w', encoding='utf-8') as f:
                f.write(config_content)
            print(f"✓ {output_path} generated successfully")
        else:
            print("✓ Dry run - config.py would be generated with the following content:")
        
        if show_masked:
            masked = mask_sensitive_values(config_content)
            print("\nConfig file contents (sensitive values masked):")
            print(masked)
        
        return True
        
    except Exception as e:
        print(f"✗ Failed to generate config.py: {e}")
        return False


# =============================================================================
# CLI Entry Point
# =============================================================================

def parse_arguments():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description='Generate config.py from environment variables',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    # Generate config.py from environment variables
    python3 -m apps.cli.ops.config_generator
    
    # Generate config.py for GitHub Actions (empty GIT_PASSWORD)
    python3 -m apps.cli.ops.config_generator --github-actions
    
    # Dry run - show what would be generated
    python3 -m apps.cli.ops.config_generator --dry-run
    
    # Generate to custom path
    python3 -m apps.cli.ops.config_generator --output /path/to/config.py
    
    # Hide masked output
    python3 -m apps.cli.ops.config_generator --quiet
        """
    )
    
    parser.add_argument('--output', '-o', type=str, default='config.py',
                        help='Output path for config.py (default: config.py)')
    parser.add_argument('--github-actions', action='store_true',
                        help='Use GitHub Actions mode (empty GIT_PASSWORD, hardcoded GIT_BRANCH)')
    parser.add_argument('--dry-run', action='store_true',
                        help='Print config without writing to file')
    parser.add_argument('--quiet', '-q', action='store_true',
                        help='Do not print masked config content')
    parser.add_argument('--proxy-pool', choices=['required', 'optional'],
                        help='When PROXY_POOL_JSON is not set, load the proxy pool from the '
                             'Proxy Coordinator. On failure, "required" stops and "optional" '
                             'continues without proxies')
    parser.add_argument('--emit-masks', action='store_true',
                        help='Only hide the proxies of the existing --output file in the '
                             'GitHub Actions log; writes nothing')
    
    return parser.parse_args()


def main():
    """Main entry point."""
    args = parse_arguments()

    if args.emit_masks:
        emit_proxy_masks(read_proxy_pool(args.output))
        return 0

    success = write_config(
        output_path=args.output,
        github_actions_mode=args.github_actions,
        dry_run=args.dry_run,
        show_masked=not args.quiet,
        proxy_pool_mode=args.proxy_pool,
    )
    
    return 0 if success else 1


if __name__ == '__main__':
    exit(main())
