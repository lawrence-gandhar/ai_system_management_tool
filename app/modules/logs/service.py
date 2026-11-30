from collections.abc import Callable
from dataclasses import asdict
from typing import Any

import anyio
import anyio.to_thread
from voice_plugin_sdk import ApiError

from app.core.config import Settings
from app.logstore.pipeline import get_pipeline
from app.logstore.query import LogFilter, QueryError
from app.logstore.reader import Budget, CursorError, LogReader, Page, Projection, preview
from app.logstore.sections import Kind, Level, Section

_CONCURRENT_READS = 4


def build_filter(**criteria: Any) -> LogFilter:
    try:
        return LogFilter.build(**criteria)
    except QueryError as exc:
        raise ApiError(422, "invalid_query", str(exc)) from exc


class LogService:
    """Runs file reads off the event loop with bounded concurrency and a per-query scan budget."""

    def __init__(self, settings: Settings):
        self._reader = LogReader(settings.log_dir)
        self._max_bytes = settings.log_scan_max_mb * 1024 * 1024
        self._timeout = settings.log_scan_timeout_s
        self._limiter: anyio.CapacityLimiter | None = None

    async def search(
        self, flt: LogFilter, *, limit: int, cursor: str | None = None, project: Projection = preview
    ) -> Page:
        return await self._run(
            lambda: self._reader.search(flt, limit=limit, cursor=cursor, budget=self._budget(), project=project)
        )

    async def tail(self, flt: LogFilter, *, after: str, limit: int) -> Page:
        return await self._run(lambda: self._reader.tail(flt, after=after, limit=limit, budget=self._budget()))

    async def entry(self, identifier: str) -> dict[str, Any]:
        found = await self._run(lambda: self._reader.get(identifier))
        if found is None:
            raise ApiError(404, "log_entry_not_found", "log entry not found")
        return found

    async def latest(self, flt: LogFilter) -> dict[str, Any] | None:
        return await self._run(lambda: self._reader.latest(flt))

    def overview(self) -> dict[str, Any]:
        return {
            "sections": list(Section),
            "kinds": list(Kind),
            "levels": list(Level),
            "health": asdict(get_pipeline().health()),
        }

    def _budget(self) -> Budget:
        return Budget(self._max_bytes, self._timeout)

    async def _run[T](self, call: Callable[[], T]) -> T:
        self._limiter = self._limiter or anyio.CapacityLimiter(_CONCURRENT_READS)
        try:
            return await anyio.to_thread.run_sync(call, limiter=self._limiter)
        except CursorError as exc:
            raise ApiError(422, "invalid_cursor", str(exc)) from exc
