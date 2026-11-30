from datetime import datetime
from typing import Literal

from pydantic import BaseModel

Level = Literal["normal", "warn", "critical"]


class CpuStats(BaseModel):
    percent: float
    per_core: list[float]
    cores: int
    load_avg: tuple[float, float, float]


class MemoryStats(BaseModel):
    total: int
    used: int
    available: int
    percent: float
    swap_total: int
    swap_used: int
    swap_percent: float
    level: Level


class VolumeStats(BaseModel):
    label: str
    path: str
    total: int
    used: int
    free: int
    percent: float
    level: Level


class StorageStats(BaseModel):
    volumes: list[VolumeStats]
    models_dir_bytes: int


class SystemSnapshot(BaseModel):
    collected_at: datetime
    cpu: CpuStats
    memory: MemoryStats
    storage: StorageStats


class HistoryPoint(BaseModel):
    ts: datetime
    cpu: float
    memory: float
    swap: float


class ModelRow(BaseModel):
    id: int
    name: str
    task: str
    provider: str
    repository_url: str | None
    status: str
    size_bytes: int
    on_host: bool
    loaded: bool
    is_default: bool


class UnregisteredModel(BaseModel):
    name: str
    task: str
    provider: str
    repository_url: str | None
    size_bytes: int


class TaskCounts(BaseModel):
    task: str
    registered: int
    downloaded: int
    unregistered: int


class ModelInventory(BaseModel):
    registered: int
    downloaded: int
    downloading: int
    failed: int
    unregistered: int
    missing_on_host: int
    loaded: int
    total_size_bytes: int
    by_task: list[TaskCounts]
    models: list[ModelRow]
    unregistered_models: list[UnregisteredModel]
    unreachable_tasks: list[str]


class ModelUsageRow(BaseModel):
    model_name: str
    service: str
    status: str | None
    users: int
    granted_users: int
    requests: int
    tokens: int
    error_rate: float


class ModelUsage(BaseModel):
    days: int
    active_users: int
    total_users: int
    rows: list[ModelUsageRow]
