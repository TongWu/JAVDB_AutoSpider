"""Versioned, shared Python/Worker snapshot wire contract."""
from typing import Literal
from pydantic import BaseModel, model_validator
from javdb.infra.config_snapshot import Reason


class ConfigSnapshotField(BaseModel):
    key: str
    source: Literal['default', 'config_module', 'override_store', 'derived', 'launch_options', 'environment', 'unknown']
    sensitive: bool
    present: bool
    value: bool | int | str | None = None


class ConfigSnapshot(BaseModel):
    schema_version: Literal[1] = 1
    consumer: Literal['api_process', 'cli_accessor', 'launched_job']
    captured_at: str
    scope: str
    unobservable: list[str]
    fields: list[ConfigSnapshotField]


class ConfigConsumer(BaseModel):
    consumer: Literal['api_process', 'cli_accessor', 'launched_job']
    status: Literal['observed', 'captured', 'unobservable', 'snapshot_unavailable']
    reason: Reason | None
    snapshot: ConfigSnapshot | None
    digest: str | None

    @model_validator(mode='after')
    def validate_evidence_state(self):
        if self.status in ('observed', 'captured'):
            valid = self.reason is None and self.snapshot is not None and self.digest is not None
        elif self.status == 'unobservable':
            valid = self.reason == 'not_observed_in_this_process' and self.snapshot is None and self.digest is None
        else:
            valid = self.reason not in (None, 'not_observed_in_this_process') and self.snapshot is None and self.digest is None
        if not valid:
            raise ValueError('Invalid evidence state')
        return self


class ConfigConsumersResponse(BaseModel):
    schema_version: Literal[1] = 1
    consumers: list[ConfigConsumer]


class ConfigJobSnapshotsResponse(ConfigConsumersResponse):
    job_id: str


class RemoteJobReceipt(BaseModel):
    """Present on Worker dispatch; absent for synchronous Python execution."""
    job_id: str | None = None
    config_snapshot_status: Literal['captured', 'snapshot_unavailable'] | None = None
