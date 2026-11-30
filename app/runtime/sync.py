import asyncio
import logging
import time
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from voice_plugin_sdk import repository_url_for

from app.db.models import AIModel, ModelStatus
from app.modules.audit import service as audit
from app.runtime.registry import Runtimes

log = logging.getLogger(__name__)


@dataclass
class SyncResult:
    registered: list[str] = field(default_factory=list)
    available: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.registered or self.available or self.unavailable)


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
                for task in sorted(self._runtimes.available_tasks()):
                    await self._sync_task(session, task, result)
                if result.changed:
                    audit.record(session, None, "model.synced", details=vars(result))
                await session.commit()
            self._last_run = time.monotonic()
            return result

    async def _sync_task(self, session, task: str, result: SyncResult) -> None:
        runtime = self._runtimes.for_task(task)
        provider = runtime.discovery_provider
        if provider is None:
            return
        try:
            found = await runtime.discover()
        except Exception:
            log.warning("model discovery failed for task %s", task, exc_info=True)
            return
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
