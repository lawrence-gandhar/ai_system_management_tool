import asyncio
import logging
import time
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from voice_plugin_sdk import DiscoveredModel, repository_url_for

from app.db.models import AIModel, ModelStatus
from app.modules.audit import service as audit
from app.runtime.registry import Runtimes

log = logging.getLogger(__name__)


@dataclass
class SyncResult:
    registered: list[str] = field(default_factory=list)
    available: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    reclassified: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.registered or self.available or self.unavailable or self.reclassified)


class ModelSync:
    def __init__(self, sessionmaker: async_sessionmaker, runtimes: Runtimes, ttl_s: float = 10.0):
        self._sessionmaker = sessionmaker
        self._runtimes = runtimes
        self._ttl_s = ttl_s
        self._lock = asyncio.Lock()
        self._last_run = float("-inf")

    async def run(self, *, force: bool = False) -> SyncResult:
        async with self._lock:
            result = SyncResult()
            if not force and time.monotonic() - self._last_run < self._ttl_s:
                return result
            async with self._sessionmaker() as session:
                discovered = await self._discover()
                await self._reclassify(session, discovered, result)
                for task, found in discovered.items():
                    await self._sync_task(session, task, found, result)
                if result.changed:
                    audit.record(session, None, "model.synced", details=vars(result))
                await session.commit()
            self._last_run = time.monotonic()
            return result

    async def _discover(self) -> dict[str, list[DiscoveredModel]]:
        discovered: dict[str, list[DiscoveredModel]] = {}
        for task in sorted(self._runtimes.available_tasks()):
            runtime = self._runtimes.for_task(task)
            if runtime.discovery_provider is None:
                continue
            try:
                discovered[task] = await runtime.discover()
            except Exception:
                log.warning("model discovery failed for task %s", task, exc_info=True)
        return discovered

    async def _reclassify(self, session, discovered: dict[str, list[DiscoveredModel]], result: SyncResult) -> None:
        """Move a registered model to the task whose runtime reports it, for example an embedding model."""
        owners: dict[tuple[str, str], str] = {}
        for task, found in discovered.items():
            runtime = self._runtimes.for_task(task)
            for item in found:
                owners[runtime.discovery_provider, runtime.canonical_ref(item.source_ref)] = task
        if not owners:
            return
        for model in await session.scalars(select(AIModel).where(AIModel.task.in_(self._runtimes.available_tasks()))):
            runtime = self._runtimes.for_task(model.task)
            task = owners.get((model.provider, runtime.canonical_ref(model.source_ref)))
            if task and task != model.task:
                model.task, model.is_default = task, False
                result.reclassified.append(model.name)
        await session.flush()

    async def _sync_task(self, session, task: str, found: list[DiscoveredModel], result: SyncResult) -> None:
        runtime = self._runtimes.for_task(task)
        provider = runtime.discovery_provider
        known = (await session.scalars(select(AIModel).where(AIModel.task == task, AIModel.provider == provider))).all()
        by_ref = {runtime.canonical_ref(m.source_ref): m for m in known}
        taken = set(await session.scalars(select(AIModel.name)))
        installed = set()
        for item in found:
            ref = runtime.canonical_ref(item.source_ref)
            installed.add(ref)
            model = by_ref.get(ref)
            if model is None and item.name not in taken:
                session.add(
                    AIModel(
                        name=item.name,
                        task=task,
                        provider=provider,
                        backend=item.backend,
                        source_ref=item.source_ref,
                        repository_url=repository_url_for(provider, item.source_ref),
                        status=ModelStatus.DOWNLOADED,
                        config={},
                    )
                )
                taken.add(item.name)
                result.registered.append(item.name)
            elif model is not None and model.status in (ModelStatus.REGISTERED, ModelStatus.FAILED):
                model.status, model.last_error = ModelStatus.DOWNLOADED, None
                result.available.append(model.name)
        for ref, model in by_ref.items():
            if ref not in installed and model.status == ModelStatus.DOWNLOADED:
                model.status = ModelStatus.REGISTERED
                result.unavailable.append(model.name)
