import asyncio
import logging

import anyio.to_thread

from app.logstore.maintenance import Maintenance

log = logging.getLogger(__name__)

INTERVAL_S = 60


class LogMaintenanceTask:
    def __init__(self, maintenance: Maintenance):
        self._maintenance = maintenance
        self._worker: asyncio.Task | None = None

    def start(self) -> None:
        if self._worker is None:
            self._worker = asyncio.create_task(self._loop(), name="log-maintenance")

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None

    async def _loop(self) -> None:
        while True:
            try:
                await anyio.to_thread.run_sync(self._maintenance.run_once)
            except Exception:
                log.exception("log maintenance failed")
            await asyncio.sleep(INTERVAL_S)
