"""Keeps the commit activity and README of project repositories up to date."""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.core.types import utcnow
from app.db.models import Project, ProjectActivity
from app.modules.projects import activity
from app.modules.projects.activity import ProjectLocks
from app.modules.projects.git_history import HistoryError

log = logging.getLogger(__name__)

CHECK_INTERVAL_S = 60


class ActivityRefreshTask:
    def __init__(self, settings: Settings, sessionmaker: async_sessionmaker, locks: ProjectLocks):
        self._settings = settings
        self._sessionmaker = sessionmaker
        self._locks = locks
        self._worker: asyncio.Task | None = None

    def start(self) -> None:
        if self._settings.activity_refresh_enabled and self._worker is None:
            self._worker = asyncio.create_task(self._loop(), name="project-activity-refresh")

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:
                log.exception("project activity refresh failed")
            await asyncio.sleep(CHECK_INTERVAL_S)

    async def _due(self) -> dict[str, list]:
        """Project ids needing a refresh, grouped by repository so each is downloaded once."""
        cutoff = utcnow() - timedelta(hours=self._settings.activity_refresh_hours)
        async with self._sessionmaker() as session:
            rows = await session.execute(
                select(Project.id, Project.github_url)
                .outerjoin(ProjectActivity, ProjectActivity.project_id == Project.id)
                .where(
                    or_(
                        ProjectActivity.project_id.is_(None),
                        ProjectActivity.repository_url != Project.github_url,
                        ProjectActivity.attempted_at < cutoff,
                    )
                )
                .order_by(ProjectActivity.attempted_at.asc().nulls_first())
            )
            due: dict[str, list] = {}
            for project_id, url in rows:
                due.setdefault(url, []).append(project_id)
        return due

    async def run_once(self) -> None:
        for url, project_ids in (await self._due()).items():
            try:
                outcome = await activity.fetch(self._settings, url)
                if isinstance(outcome, HistoryError):
                    log.warning("could not refresh %s: %s", url, outcome)
                for project_id in project_ids:
                    with self._locks.claim(project_id) as claimed:
                        if claimed:
                            async with self._sessionmaker() as session:
                                await activity.store(session, self._settings, project_id, url, outcome)
            except Exception:
                log.exception("could not refresh %s", url)
