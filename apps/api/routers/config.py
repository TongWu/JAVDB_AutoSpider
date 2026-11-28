"""Configuration routes."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query

from apps.api.infra.auth import _require_auth, require_role
from apps.api.schemas.payloads import ConfigResponse, StatusOkResponse
from apps.api.services import config_service, config_snapshots
from apps.api.schemas.config_snapshots import ConfigConsumersResponse, ConfigJobSnapshotsResponse
from apps.api.services.job_store import validate_job_id

router = APIRouter(prefix="/api")


@router.get("/config", response_model=ConfigResponse)
async def get_config(
    include_secrets: bool = Query(False, description="Admin-only: return unmasked secrets"),
    current=Depends(_require_auth),
):
    if include_secrets and current.get("role") != "admin":
        raise HTTPException(status_code=403, detail="include_secrets requires admin role")
    return config_service.get_config_payload(current["sub"], include_secrets=include_secrets)


@router.get("/config/meta")
async def get_config_meta(_: Dict[str, Any] = Depends(_require_auth)):
    return config_service.get_config_meta_payload()


@router.put("/config", response_model=StatusOkResponse)
async def update_config(
    config_updates: Dict[str, Any],
    current=Depends(require_role("admin")),
):
    return config_service.update_config_payload(config_updates, current["sub"])


__all__ = ["get_config", "get_config_meta", "router", "update_config"]


@router.get('/config/consumers', response_model=ConfigConsumersResponse, response_model_exclude_unset=True)
async def get_config_consumers(current=Depends(require_role('admin'))):
    return config_snapshots.get_consumers()


@router.get('/config/job-snapshots/{job_id}', response_model=ConfigJobSnapshotsResponse, response_model_exclude_unset=True)
def get_config_job_snapshots(job_id: str, current=Depends(require_role('admin'))):
    validate_job_id(job_id)
    return config_snapshots.get_job_snapshots(job_id)
