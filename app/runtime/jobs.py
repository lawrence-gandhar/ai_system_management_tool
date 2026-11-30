import asyncio
import logging
import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.types import utcnow
from app.db.models import AIModel, DownloadJob, JobStatus, ModelStatus
from app.runtime.registry import Runtimes, to_spec

log = logging.getLogger(__name__)
FLUSH_INTERVAL_S = 1.0


class _Progress:
    def __init__(self):
        self.pct = 0.0

    def update(self, pct: float) -> None:
        self.pct = max(self.pct, pct)


class JobManager:
    def __init__(self, sessionmaker: async_sessionmaker, runtimes: Runtimes):
        self._sessionmaker = sessionmaker
        self._runtimes = runtimes
        self._tasks: set[asyncio.Task] = set()

    async def recover_interrupted(self) -> None:
        async with self._sessionmaker() as session:
            await session.execute(
                update(DownloadJob)
                .where(DownloadJob.status == JobStatus.RUNNING)
                .values(status=JobStatus.FAILED, message="interrupted by restart", finished_at=utcnow())
            )
            await session.execute(
                update(AIModel).where(AIModel.status == ModelStatus.DOWNLOADING).values(status=ModelStatus.FAILED)
            )
            await session.commit()

    async def start(self, model_id: int) -> DownloadJob:
        async with self._sessionmaker() as session:
            model = await session.get(AIModel, model_id)
            job = DownloadJob(model_id=model_id)
            session.add(job)
            model.status, model.last_error = ModelStatus.DOWNLOADING, None
            await session.commit()
            spec = to_spec(model)
        task = asyncio.create_task(self._run(job.id, spec))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    async def shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _run(self, job_id: uuid.UUID, spec) -> None:
        progress = _Progress()
        flusher = asyncio.create_task(self._flush(job_id, progress))
        error: str | None = None
        try:
            runtime = self._runtimes.for_task(spec.task)
            await runtime.download(spec, progress.update)
        except asyncio.CancelledError:
            error = "cancelled"
            raise
        except Exception as exc:
            log.exception("model download failed", extra={"model": spec.name})
            error = (str(exc) or type(exc).__name__)[:500]
        finally:
            flusher.cancel()
            await self._finish(job_id, spec.id, error)

    async def _flush(self, job_id: uuid.UUID, progress: _Progress) -> None:
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_S)
            async with self._sessionmaker() as session:
                await session.execute(
                    update(DownloadJob).where(DownloadJob.id == job_id).values(progress_pct=progress.pct)
                )
                await session.commit()

    async def _finish(self, job_id: uuid.UUID, model_id: int, error: str | None) -> None:
        async with asyncio.timeout(10), self._sessionmaker() as session:
            job, model = await session.get(DownloadJob, job_id), await session.get(AIModel, model_id)
            job.finished_at = utcnow()
            if error is None:
                job.status, job.progress_pct = JobStatus.SUCCEEDED, 100.0
                if model:
                    model.status, model.last_error = ModelStatus.DOWNLOADED, None
            else:
                job.status, job.message = JobStatus.FAILED, error
                if model:
                    model.status, model.last_error = ModelStatus.FAILED, error
            await session.commit()


def latest_jobs_query(model_id: int | None = None):
    stmt = select(DownloadJob).order_by(DownloadJob.started_at.desc())
    return stmt.where(DownloadJob.model_id == model_id) if model_id else stmt
