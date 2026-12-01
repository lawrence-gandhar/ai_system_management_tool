"""Commit activity of project repositories: refreshing it (with the README) and reporting on it."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta

from sqlalchemy import case, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import ApiError

from app.core.config import Settings
from app.core.deps import Principal
from app.core.ratelimit import SlidingWindowLimiter
from app.core.types import as_utc, utcnow
from app.db.models import Project, ProjectActivity, ProjectCommitDay, Role, User
from app.modules.audit import service as audit
from app.modules.projects import git_history, github, readmes
from app.modules.projects.git_history import History, HistoryError
from app.modules.projects.schemas import (
    ActivityOverview,
    ActivityTotals,
    Contributor,
    PersonActivity,
    ProjectActivityOut,
    ProjectActivityRow,
)
from app.modules.projects.service import Access, get_project

DEFAULT_INACTIVE_DAYS = 14


class ProjectLocks:
    """Allows one refresh per project at a time within this process."""

    def __init__(self):
        self._busy: set[uuid.UUID] = set()

    @contextmanager
    def claim(self, project_id: uuid.UUID) -> Iterator[bool]:
        if project_id in self._busy:
            yield False
            return
        self._busy.add(project_id)
        try:
            yield True
        finally:
            self._busy.discard(project_id)


async def fetch(settings: Settings, repository_url: str) -> History | HistoryError:
    try:
        repository = github.parse_repo_url(repository_url)
        return await git_history.fetch_history(
            repository,
            git_bin=settings.git_bin,
            timeout_s=settings.git_timeout_s,
            readme_max_bytes=settings.readme_max_kb * 1024,
        )
    except HistoryError as exc:
        return exc


async def store(
    session: AsyncSession, settings: Settings, project_id: uuid.UUID, url: str, outcome: History | HistoryError
) -> bool:
    """Save a refresh and commit. Returns False if the project or its repository changed meanwhile."""
    project = await session.get(Project, project_id, populate_existing=True)
    if project is None or project.github_url != url:
        return False
    try:
        state = await session.get(ProjectActivity, project_id, populate_existing=True)
        if state is None:
            state = ProjectActivity(project_id=project_id, repository_url=url, attempted_at=utcnow())
            session.add(state)
        stale = state.repository_url != url
        state.repository_url, state.attempted_at = url, utcnow()
        if stale or isinstance(outcome, History):
            await session.execute(delete(ProjectCommitDay).where(ProjectCommitDay.project_id == project_id))
        if isinstance(outcome, History):
            state.fetched_at, state.last_commit_at, state.error = state.attempted_at, outcome.last_commit_at, None
            session.add_all(
                ProjectCommitDay(
                    project_id=project_id, author_email=d.email, author_name=d.name, day=d.day, commits=d.commits
                )
                for d in outcome.days
            )
        else:
            state.error = str(outcome)[:300]
            if stale:
                state.fetched_at = state.last_commit_at = None
        await session.commit()
    except IntegrityError:  # the project was deleted while its history was being saved
        await session.rollback()
        return False
    if isinstance(outcome, History) and outcome.readme is not None:
        await readmes.sync_repository_readme(session, settings, project_id, outcome.readme)
    return True


def _window_start(days: int) -> date:
    """First UTC day of a window of ``days`` days ending today."""
    return utcnow().date() - timedelta(days=days - 1)


def _sum_since(days: int):
    today = utcnow().date()
    in_window = ProjectCommitDay.day.between(_window_start(days), today)
    return func.coalesce(func.sum(case((in_window, ProjectCommitDay.commits), else_=0)), 0)


def _count_columns():
    return (
        func.coalesce(func.sum(ProjectCommitDay.commits), 0).label("total"),
        func.max(ProjectCommitDay.day).label("last_day"),
        _sum_since(7).label("week"),
        _sum_since(30).label("month"),
    )


def _utc(value: datetime | None) -> datetime | None:
    return as_utc(value) if value else None


def _totals(project: Project, state: ProjectActivity | None, counts) -> ActivityTotals:
    if state is None or state.repository_url != project.github_url:
        return ActivityTotals()
    fetched = state.fetched_at is not None
    return ActivityTotals(
        fetched_at=_utc(state.fetched_at),
        attempted_at=_utc(state.attempted_at),
        error=state.error,
        last_commit_at=_utc(state.last_commit_at),
        commits_total=(counts.total if counts else 0) if fetched else None,
        commits_7d=(counts.week if counts else 0) if fetched else None,
        commits_30d=(counts.month if counts else 0) if fetched else None,
    )


async def _contributors(session: AsyncSession, project: Project) -> list[Contributor]:
    rows = (
        await session.execute(
            select(
                ProjectCommitDay.author_email,
                func.max(ProjectCommitDay.author_name).label("name"),
                *_count_columns(),
            )
            .join(ProjectActivity, ProjectActivity.project_id == ProjectCommitDay.project_id)
            .where(ProjectCommitDay.project_id == project.id, ProjectActivity.repository_url == project.github_url)
            .group_by(ProjectCommitDay.author_email)
        )
    ).all()
    users = await _users_by_email(session, [r.author_email for r in rows])
    contributors = [
        Contributor(
            email=r.author_email,
            name=users[r.author_email].full_name if r.author_email in users else r.name,
            user_id=users[r.author_email].id if r.author_email in users else None,
            commits_total=r.total,
            commits_7d=r.week,
            commits_30d=r.month,
            last_commit_on=r.last_day,
        )
        for r in rows
    ]
    return sorted(contributors, key=lambda c: (-c.commits_30d, -c.commits_total, c.email))


async def _users_by_email(session: AsyncSession, emails: list[str]) -> dict[str, User]:
    if not emails:
        return {}
    return {u.email: u for u in await session.scalars(select(User).where(User.email.in_(emails)))}


async def get_activity(session: AsyncSession, actor: Principal, project_id: uuid.UUID) -> ProjectActivityOut:
    """Totals for anyone who can view the project; contributors for admins only."""
    project, _ = await get_project(session, actor, project_id)
    state = await session.get(ProjectActivity, project_id)
    counts = (await session.execute(select(*_count_columns()).where(ProjectCommitDay.project_id == project_id))).one()
    return ProjectActivityOut(
        **_totals(project, state, counts).model_dump(),
        contributors=await _contributors(session, project) if actor.is_admin else None,
    )


async def refresh(
    session: AsyncSession,
    settings: Settings,
    limiter: SlidingWindowLimiter,
    locks: ProjectLocks,
    actor: Principal,
    project_id: uuid.UUID,
    ip: str | None,
) -> ProjectActivityOut:
    project, _ = await get_project(session, actor, project_id, Access.EDIT)
    url = project.github_url
    with locks.claim(project_id) as claimed:
        if not claimed:
            raise ApiError(409, "refresh_in_progress", "this project is already being refreshed")
        if (wait := limiter.hit(str(actor.user_id), settings.activity_refreshes_per_minute)) is not None:
            raise ApiError(429, "too_many_refreshes", "too many refreshes", headers={"Retry-After": str(int(wait))})
        await session.commit()  # release the database connection while git runs
        outcome = await fetch(settings, url)
        session.expunge_all()
        await get_project(session, actor, project_id, Access.EDIT)
        audit.record(
            session,
            actor.user_id,
            "project.activity_refreshed",
            target_type="project",
            target_id=project_id,
            details={"github_url": url, "error": str(outcome) if isinstance(outcome, HistoryError) else None},
            ip=ip,
        )
        if not await store(session, settings, project_id, url, outcome):
            raise ApiError(409, "project_changed", "the project changed during the refresh; try again")
    return await get_activity(session, actor, project_id)


async def _project_rows(session: AsyncSession, inactive_days: int) -> list[ProjectActivityRow]:
    counts = {
        r.project_id: r
        for r in await session.execute(
            select(ProjectCommitDay.project_id, *_count_columns()).group_by(ProjectCommitDay.project_id)
        )
    }
    pairs = await session.execute(
        select(Project, ProjectActivity).outerjoin(ProjectActivity, ProjectActivity.project_id == Project.id)
    )
    cutoff = utcnow() - timedelta(days=inactive_days)
    rows = []
    for project, state in pairs:
        totals = _totals(project, state, counts.get(project.id))
        last = totals.last_commit_at
        rows.append(
            ProjectActivityRow(
                **totals.model_dump(),
                project_id=project.id,
                name=project.name,
                owner_email=project.owner.email,
                github_url=project.github_url,
                inactive=totals.fetched_at is not None and (last is None or last < cutoff),
            )
        )
    # Least recently active first; projects without data go last because nothing is known about them.
    return sorted(
        rows,
        key=lambda r: (
            r.fetched_at is None,
            r.last_commit_at is not None,
            r.last_commit_at.timestamp() if r.last_commit_at else 0,
            r.name.lower(),
        ),
    )


async def _people(session: AsyncSession) -> list[PersonActivity]:
    current = (
        await session.execute(
            select(ProjectActivity.project_id, ProjectActivity.repository_url)
            .join(Project, Project.id == ProjectActivity.project_id)
            .where(ProjectActivity.repository_url == Project.github_url, ProjectActivity.fetched_at.is_not(None))
            .order_by(ProjectActivity.fetched_at.desc())
        )
    ).all()
    # A repository registered in several projects counts once, using its freshest copy.
    freshest: dict[str, uuid.UUID] = {}
    for project_id, url in current:
        freshest.setdefault(url.lower(), project_id)
    rows = (
        await session.execute(
            select(
                ProjectCommitDay.author_email,
                func.max(ProjectCommitDay.author_name).label("name"),
                func.count(ProjectCommitDay.project_id.distinct()).label("repositories"),
                *_count_columns(),
            )
            .where(ProjectCommitDay.project_id.in_(list(freshest.values())))
            .group_by(ProjectCommitDay.author_email)
        )
    ).all()
    users = await _users_by_email(session, [r.author_email for r in rows])
    people = [
        PersonActivity(
            email=r.author_email,
            name=users[r.author_email].full_name if r.author_email in users else r.name,
            user_id=users[r.author_email].id if r.author_email in users else None,
            repositories=r.repositories,
            commits_total=r.total,
            commits_7d=r.week,
            commits_30d=r.month,
            last_commit_on=r.last_day,
        )
        for r in rows
    ]
    seen = {p.email for p in people}
    staff = await session.scalars(
        select(User).where(User.role == Role.STAFF, User.is_active, User.deleted_at.is_(None))
    )
    people += [PersonActivity(email=u.email, name=u.full_name, user_id=u.id) for u in staff if u.email not in seen]
    return sorted(people, key=lambda p: (-p.commits_30d, -p.commits_total, p.email))


async def overview(
    session: AsyncSession, *, inactive_days: int = DEFAULT_INACTIVE_DAYS, inactive_only: bool = False
) -> ActivityOverview:
    """Activity across all projects. Callers must restrict this to administrators."""
    projects = await _project_rows(session, inactive_days)
    if inactive_only:
        projects = [p for p in projects if p.inactive]
    return ActivityOverview(inactive_days=inactive_days, projects=projects, people=await _people(session))
