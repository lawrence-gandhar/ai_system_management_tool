import asyncio
import os
import time
from collections import deque
from pathlib import Path

import anyio.to_thread
import psutil
from voice_plugin_sdk import dir_size

from app.core.config import Settings
from app.core.types import utcnow
from app.modules.system.schemas import (
    CpuStats,
    HistoryPoint,
    Level,
    MemoryStats,
    StorageStats,
    SystemSnapshot,
    VolumeStats,
)

SWAP_ESCALATE_PCT = 50.0
SNAPSHOT_TTL_S = 2.0
DIR_SIZE_TTL_S = 60.0


def level_for(percent: float, warn: float, critical: float) -> Level:
    if percent >= critical:
        return "critical"
    return "warn" if percent >= warn else "normal"


def escalate(level: Level) -> Level:
    return {"normal": "warn", "warn": "critical", "critical": "critical"}[level]  # type: ignore[return-value]


def _existing_ancestor(path: Path) -> Path:
    path = path.resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


class HostMetrics:
    def __init__(self, settings: Settings, models_dir: Path, history_size: int = 120):
        self._settings = settings
        self._models_dir = models_dir
        self._history: deque[HistoryPoint] = deque(maxlen=history_size)
        self._lock = asyncio.Lock()
        self._snapshot: SystemSnapshot | None = None
        self._snapshot_at = float("-inf")
        self._dir_bytes = 0
        self._dir_at = float("-inf")
        psutil.cpu_percent(interval=None)

    async def snapshot(self) -> SystemSnapshot:
        async with self._lock:
            now = time.monotonic()
            if self._snapshot is None or now - self._snapshot_at >= SNAPSHOT_TTL_S:
                if now - self._dir_at >= DIR_SIZE_TTL_S:
                    self._dir_bytes = await anyio.to_thread.run_sync(dir_size, self._models_dir)
                    self._dir_at = now
                self._snapshot = await anyio.to_thread.run_sync(self._collect)
                self._snapshot_at = now
                self._history.append(
                    HistoryPoint(
                        ts=self._snapshot.collected_at,
                        cpu=self._snapshot.cpu.percent,
                        memory=self._snapshot.memory.percent,
                        swap=self._snapshot.memory.swap_percent,
                    )
                )
            return self._snapshot

    def history(self) -> list[HistoryPoint]:
        return list(self._history)

    def _collect(self) -> SystemSnapshot:
        return SystemSnapshot(
            collected_at=utcnow(),
            cpu=self._cpu(),
            memory=self._memory(),
            storage=StorageStats(volumes=self._volumes(), models_dir_bytes=self._dir_bytes),
        )

    @staticmethod
    def _cpu() -> CpuStats:
        per_core = psutil.cpu_percent(interval=None, percpu=True)
        return CpuStats(
            percent=round(sum(per_core) / len(per_core), 1) if per_core else 0.0,
            per_core=[round(c, 1) for c in per_core],
            cores=psutil.cpu_count(logical=True) or len(per_core),
            load_avg=tuple(round(v, 2) for v in os.getloadavg()),
        )

    def _memory(self) -> MemoryStats:
        vm, swap = psutil.virtual_memory(), psutil.swap_memory()
        level = level_for(vm.percent, self._settings.memory_warn_pct, self._settings.memory_critical_pct)
        if swap.total and swap.percent >= SWAP_ESCALATE_PCT:
            level = escalate(level)
        return MemoryStats(
            total=vm.total,
            used=vm.total - vm.available,
            available=vm.available,
            percent=round(vm.percent, 1),
            swap_total=swap.total,
            swap_used=swap.used,
            swap_percent=round(swap.percent, 1),
            level=level,
        )

    def _volumes(self) -> list[VolumeStats]:
        targets = (("Models", self._models_dir), ("Application", Path.cwd()))
        by_device: dict[int, tuple[list[str], Path]] = {}
        for label, path in targets:
            anchor = _existing_ancestor(path)
            labels, _ = by_device.setdefault(anchor.stat().st_dev, ([], anchor))
            labels.append(label)
        volumes = []
        for labels, anchor in by_device.values():
            usage = psutil.disk_usage(str(anchor))
            volumes.append(
                VolumeStats(
                    label=" & ".join(labels),
                    path=str(anchor),
                    total=usage.total,
                    used=usage.used,
                    free=usage.free,
                    percent=round(usage.percent, 1),
                    level=level_for(usage.percent, self._settings.disk_warn_pct, self._settings.disk_critical_pct),
                )
            )
        return volumes
