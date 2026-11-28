"""Request and response schema definitions for the API layer."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator

from apps.api.infra.security import (
    _is_valid_javdb_host,
    _sanitize_output_filename,
)


class HtmlPayload(BaseModel):
    html: str = Field(..., max_length=5 * 1024 * 1024)
    page_num: int = Field(1, ge=1, le=9999)


class UrlPayload(BaseModel):
    url: str
    page_num: int = 1
    use_proxy: bool = True
    use_cf_bypass: bool = True
    use_cookie: bool = False


class CrawlIndexPayload(BaseModel):
    url: str
    start_page: int = 1
    end_page: Optional[int] = None
    crawl_all: bool = False
    use_proxy: bool = True
    use_cf_bypass: bool = True
    use_cookie: bool = False
    max_consecutive_empty: int = 2
    page_delay: float = 1.0


class CliProxyOverridePayload(BaseModel):
    use_proxy: bool = False
    no_proxy: bool = False

    @model_validator(mode="after")
    def validate_proxy_override(self):
        if self.use_proxy and self.no_proxy:
            raise ValueError("use_proxy and no_proxy cannot both be true")
        return self


class SpiderJobPayload(CliProxyOverridePayload):
    url: Optional[str] = None
    start_page: int = 1
    end_page: Optional[int] = None
    crawl_all: bool = False
    phase: Literal["1", "2", "all"] = "all"
    ignore_history: bool = False
    use_history: bool = False
    ignore_release_date: bool = False
    no_rclone_filter: bool = False
    disable_all_filters: bool = False
    enable_dedup: bool = False
    enable_redownload: bool = False
    redownload_threshold: Optional[float] = None
    dry_run: bool = False
    max_movies_phase1: Optional[int] = None
    max_movies_phase2: Optional[int] = None


class HealthResponse(BaseModel):
    status: str = "ok"
    rust_core_available: bool = False


class LoginPayload(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordPayload(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=256)


class DailyTaskPayload(CliProxyOverridePayload):
    start_page: int = Field(1, ge=1, le=200)
    end_page: int = Field(10, ge=1, le=200)
    all: bool = False
    ignore_history: bool = False
    phase: str = Field("all")
    output_file: Optional[str] = None
    dry_run: bool = False
    ignore_release_date: bool = False
    max_movies_phase1: Optional[int] = Field(None, ge=1, le=10000)
    max_movies_phase2: Optional[int] = Field(None, ge=1, le=10000)
    pikpak_individual: bool = False
    mode: str = Field("pipeline")

    @field_validator("phase")
    @classmethod
    def valid_phase(cls, value: str) -> str:
        if value not in {"1", "2", "all"}:
            raise ValueError("phase must be one of 1, 2, all")
        return value

    @field_validator("mode")
    @classmethod
    def valid_mode(cls, value: str) -> str:
        if value not in {"pipeline", "spider"}:
            raise ValueError("mode must be one of pipeline, spider")
        return value

    @field_validator("end_page")
    @classmethod
    def valid_page_range(cls, value: int, info) -> int:
        start_page = info.data.get("start_page", 1)
        if value < start_page:
            raise ValueError("end_page must be >= start_page")
        return value

    @field_validator("output_file")
    @classmethod
    def valid_output_file(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _sanitize_output_filename(value)


class AdhocTaskPayload(CliProxyOverridePayload):
    url: str = Field(..., min_length=1, max_length=2048)
    start_page: int = Field(1, ge=1, le=200)
    end_page: int = Field(1, ge=1, le=200)
    history_filter: bool = False
    date_filter: bool = False
    phase: str = Field("all")
    qb_category: Optional[str] = Field(None, max_length=255)
    dry_run: bool = False
    ignore_release_date: bool = True
    max_movies_phase1: Optional[int] = Field(None, ge=1, le=10000)
    max_movies_phase2: Optional[int] = Field(None, ge=1, le=10000)

    @field_validator("phase")
    @classmethod
    def valid_phase(cls, value: str) -> str:
        if value not in {"1", "2", "all"}:
            raise ValueError("phase must be one of 1, 2, all")
        return value

    @field_validator("url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        if not _is_valid_javdb_host(value):
            raise ValueError("url must target a valid javdb.com host")
        return value

    @field_validator("end_page")
    @classmethod
    def valid_page_range(cls, value: int, info) -> int:
        start_page = info.data.get("start_page", 1)
        if value < start_page:
            raise ValueError("end_page must be >= start_page")
        return value


class HealthCheckPayload(CliProxyOverridePayload):
    check_smtp: bool = True


class ExploreResolvePayload(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    page_num: int = Field(1, ge=1, le=9999)
    use_proxy: bool = True
    use_cookie: bool = True

    @field_validator("url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        if not _is_valid_javdb_host(value):
            raise ValueError("url must target a valid javdb.com host")
        return value


class ExploreCookiePayload(BaseModel):
    cookie: str = Field(..., min_length=1, max_length=4096)


class ExploreMagnetPayload(BaseModel):
    magnet: str = Field(..., min_length=1, max_length=4096)
    title: str = Field("", max_length=255)
    category: Optional[str] = Field(None, max_length=255)

    @field_validator("magnet")
    @classmethod
    def valid_magnet(cls, value: str) -> str:
        if not value.startswith("magnet:?"):
            raise ValueError("magnet must start with magnet:?")
        return value


class ExploreOneClickPayload(BaseModel):
    detail_url: str = Field(..., min_length=1, max_length=2048)
    use_proxy: bool = True
    use_cookie: bool = True
    category: Optional[str] = Field(None, max_length=255)

    @field_validator("detail_url")
    @classmethod
    def valid_detail_url(cls, value: str) -> str:
        if not _is_valid_javdb_host(value):
            raise ValueError("detail_url must target a valid javdb.com host")
        return value


class ExploreIndexStatusPayload(BaseModel):
    movies: list[dict[str, str]] = Field(default_factory=list)
    use_proxy: bool = True
    use_cookie: bool = True


class VideoCodeSearchPayload(BaseModel):
    video_code: str = Field(..., min_length=1, max_length=64)
    use_proxy: bool = True
    use_cookie: bool = True
    f: str = Field("all", max_length=32)

    @field_validator("video_code", "f", mode="before")
    @classmethod
    def strip_whitespace(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip()
        return v


# ---------------------------------------------------------------------------
# Response models — wrap existing dict-shaped returns so generated TS types
# (via openapi-typescript) are useful for FE consumers. These intentionally
# keep wire-format JSON identical to the prior ad-hoc dicts; `extra="allow"`
# lets the backend evolve fields without immediately breaking the schema.
# ---------------------------------------------------------------------------


class _AllowExtra(BaseModel):
    """Permissive base for response models whose underlying dicts may grow."""

    model_config = ConfigDict(extra="allow")


class JobSummaryResponse(_AllowExtra):
    """Per-job summary returned by /api/tasks endpoints."""

    job_id: str
    kind: Optional[str] = None
    mode: Optional[str] = None
    url: Optional[str] = None
    status: str
    created_at: Optional[str] = None
    completed_at: Optional[str] = None
    command: Optional[List[str]] = None
    source: Optional[str] = None
    result_path: Optional[str] = None
    result_summary: Optional[Dict[str, Any]] = None
    log_size: Optional[int] = None
    log: Optional[str] = None


class TriggerTaskResponse(_AllowExtra):
    """Returned by POST /api/tasks/daily and POST /api/tasks/adhoc."""

    config_snapshot_status: Literal['captured', 'snapshot_unavailable']
    job_id: str
    status: str
    created_at: str


class NextScheduleInfo(_AllowExtra):
    source: str
    cron_pipeline: str
    cron_spider: str


class ListTasksResponse(_AllowExtra):
    tasks: List[JobSummaryResponse]
    next_schedule: NextScheduleInfo


class TaskStatsResponse(_AllowExtra):
    daily_success: int
    daily_failed: int
    daily_running: int
    adhoc_running: int


class SpiderJobSubmitResponse(_AllowExtra):
    config_snapshot_status: Literal['captured', 'snapshot_unavailable']
    job_id: str
    status: str
    cli_args: List[str]


class SpiderJobStatusResponse(_AllowExtra):
    job_id: str
    status: str
    pid: Optional[int] = None
    cli_args: List[str]
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    return_code: Optional[int] = None
    output: Optional[List[str]] = None
    csv_path: Optional[str] = None
    session_id: Optional[str] = None
    error: Optional[str] = None


class LoginResponse(_AllowExtra):
    access_token: str
    refresh_token: str
    token_type: str
    expires_in: int
    csrf_token: str
    role: str
    username: str


class RefreshTokenResponse(_AllowExtra):
    access_token: str
    token_type: str
    expires_in: int


class StatusOkResponse(BaseModel):
    status: str = "ok"


class JavdbLoginRefreshResponse(_AllowExtra):
    """Returned by POST /api/login/refresh — wraps the JavDB login CLI run."""

    status: str
    output: str


class JavdbLoginRefreshPayload(BaseModel):
    """Optional request body for POST /api/login/refresh.

    Empty body (or omitted body) defaults to proxy_mode='auto', which preserves
    the original behavior. Existing callers that POST without a body still work.
    """

    proxy_mode: Literal["auto", "none", "single", "pool"] = "auto"
    # When proxy_mode == "single", use this URL directly. Falls back to
    # PROXY_HTTP from config when omitted.
    proxy_url: Optional[str] = None
    # When proxy_mode == "pool", try entries in order. If a 'pool_names'
    # subset is given, only try those names; else try every entry in
    # PROXY_POOL until one succeeds.
    pool_names: Optional[List[str]] = None
    # How many proxies to try before giving up (default = all).
    max_attempts: Optional[int] = None


class JavdbLoginRefreshResponseV2(BaseModel):
    """Structured response for POST /api/login/refresh with categorized errors."""

    status: Literal["ok", "failed"]
    # Categorized error code when status == "failed"
    error_category: Optional[Literal[
        "invalid_credentials",
        "ip_banned",
        "captcha_failed",
        "cloudflare_blocked",
        "connection_error",
        "no_credentials",
        "no_proxy_succeeded",
        "unknown",
    ]] = None
    # Friendly summary message for the user (single line)
    message: str
    # Which proxy succeeded, or which were tried before failing
    proxy_used: Optional[str] = None
    attempts: List[Dict[str, Any]] = []
    # Raw output of the last attempt — for the user's "Show details" collapsible
    output: str = ""


class ConfigResponse(RootModel[Dict[str, Any]]):
    """GET /api/config returns the masked runtime config dict verbatim."""


class ExploreResolveResponse(_AllowExtra):
    url: str
    page_type: str
    detail: Optional[Dict[str, Any]] = None
    index: Optional[Dict[str, Any]] = None


class ExploreOneClickResponse(_AllowExtra):
    status: str
    selected: Optional[Dict[str, Any]] = None
    video_code: Optional[str] = None


class ExploreIndexStatusItem(_AllowExtra):
    downloaded: bool
    has_uncensored: bool


class ExploreIndexStatusResponse(_AllowExtra):
    items: Dict[str, ExploreIndexStatusItem]


class VideoCodeSearchResponse(_AllowExtra):
    video_code: str
    search_url: str
    movies: List[Dict[str, Any]]
    exact_match_entry: Optional[Dict[str, str]] = None
    letter_suffix_fallback_searched: bool


__all__ = [
    "AdhocTaskPayload",
    "ChangePasswordPayload",
    "ConfigResponse",
    "CrawlIndexPayload",
    "DailyTaskPayload",
    "ExploreCookiePayload",
    "ExploreIndexStatusPayload",
    "ExploreIndexStatusResponse",
    "ExploreMagnetPayload",
    "ExploreOneClickPayload",
    "ExploreOneClickResponse",
    "ExploreResolvePayload",
    "ExploreResolveResponse",
    "HealthCheckPayload",
    "HealthResponse",
    "HtmlPayload",
    "JavdbLoginRefreshPayload",
    "JavdbLoginRefreshResponse",
    "JavdbLoginRefreshResponseV2",
    "JobSummaryResponse",
    "ListTasksResponse",
    "LoginPayload",
    "LoginResponse",
    "NextScheduleInfo",
    "RefreshTokenResponse",
    "SpiderJobPayload",
    "SpiderJobStatusResponse",
    "SpiderJobSubmitResponse",
    "StatusOkResponse",
    "TaskStatsResponse",
    "TriggerTaskResponse",
    "UrlPayload",
    "VideoCodeSearchPayload",
    "VideoCodeSearchResponse",
]
