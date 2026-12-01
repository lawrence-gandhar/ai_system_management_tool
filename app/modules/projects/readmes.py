"""README files attached to a project."""

import logging
import uuid
from collections.abc import Sequence

from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlalchemy.orm.exc import StaleDataError
from voice_plugin_sdk import ApiError

from app.core.config import Settings
from app.core.deps import Principal
from app.core.ratelimit import SlidingWindowLimiter
from app.db.models import ProjectReadme, ReadmeSource
from app.modules.audit import service as audit
from app.modules.projects import github
from app.modules.projects.schemas import ReadmeCreate, ReadmeUpdate
from app.modules.projects.service import Access, get_project

log = logging.getLogger(__name__)

MAX_READMES = 20
IMPORT_FILENAME = "README.md"


def _max_bytes(settings: Settings) -> int:
    return settings.readme_max_kb * 1024


def _clean(settings: Settings, content: str) -> str:
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    if not content.strip():
        raise ApiError(422, "readme_empty", "README content is empty")
    if "\x00" in content:
        raise ApiError(422, "readme_invalid", "README contains binary data")
    if len(content.encode()) > _max_bytes(settings):
        raise ApiError(413, "readme_too_large", f"README exceeds {settings.readme_max_kb} KB")
    return content


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ApiError(415, "readme_encoding", "README must be UTF-8 text") from exc


def _conflict() -> ApiError:
    return ApiError(409, "readme_conflict", "this README changed since you opened it; reload and try again")


async def list_readmes(session: AsyncSession, actor: Principal, project_id: uuid.UUID) -> Sequence[ProjectReadme]:
    """Readmes without their content."""
    await get_project(session, actor, project_id)
    return (
        await session.scalars(
            select(ProjectReadme)
            .options(defer(ProjectReadme.content, raiseload=True))
            .where(ProjectReadme.project_id == project_id)
            .order_by(ProjectReadme.filename)
        )
    ).all()


async def _find(session: AsyncSession, project_id: uuid.UUID, readme_id: uuid.UUID) -> ProjectReadme:
    readme = await session.get(ProjectReadme, readme_id)
    if readme is None or readme.project_id != project_id:
        raise ApiError(404, "readme_not_found", "README not found")
    return readme


async def get_readme(
    session: AsyncSession, actor: Principal, project_id: uuid.UUID, readme_id: uuid.UUID
) -> ProjectReadme:
    await get_project(session, actor, project_id)
    return await _find(session, project_id, readme_id)


async def featured_readme(session: AsyncSession, actor: Principal, project_id: uuid.UUID) -> ProjectReadme | None:
    """``README.md`` if the project has one, otherwise its first file by name."""
    await get_project(session, actor, project_id)
    return await session.scalar(
        select(ProjectReadme)
        .where(ProjectReadme.project_id == project_id)
        .order_by(func.lower(ProjectReadme.filename) != IMPORT_FILENAME.lower(), ProjectReadme.filename)
        .limit(1)
        # list_readmes may already hold this row with its content deferred.
        .execution_options(populate_existing=True)
    )


async def _by_filename(session: AsyncSession, project_id: uuid.UUID, filename: str) -> ProjectReadme | None:
    return await session.scalar(
        select(ProjectReadme)
        .where(ProjectReadme.project_id == project_id, func.lower(ProjectReadme.filename) == filename.lower())
        .limit(1)
    )


def _audit(session: AsyncSession, actor: Principal | None, action: str, readme: ProjectReadme, ip: str | None) -> None:
    audit.record(
        session,
        actor.user_id if actor else None,
        action,
        target_type="project",
        target_id=readme.project_id,
        details={"readme_id": str(readme.id), "filename": readme.filename, "source": readme.source},
        ip=ip,
    )


async def _add(
    session: AsyncSession,
    actor: Principal | None,
    project_id: uuid.UUID,
    filename: str,
    content: str,
    source: ReadmeSource,
    action: str,
    ip: str | None,
) -> ProjectReadme:
    count = await session.scalar(
        select(func.count()).select_from(ProjectReadme).where(ProjectReadme.project_id == project_id)
    )
    if count >= MAX_READMES:
        raise ApiError(409, "too_many_readmes", f"a project can hold at most {MAX_READMES} README files")
    readme = ProjectReadme(id=uuid.uuid4(), project_id=project_id, filename=filename, content=content, source=source)
    session.add(readme)
    _audit(session, actor, action, readme, ip)
    try:
        await session.commit()
    except IntegrityError as exc:
        raise ApiError(409, "readme_exists", f"{filename} already exists in this project") from exc
    return readme


async def create_readme(
    session: AsyncSession,
    settings: Settings,
    actor: Principal,
    project_id: uuid.UUID,
    data: ReadmeCreate,
    ip: str | None,
    source: ReadmeSource = ReadmeSource.MANUAL,
) -> ProjectReadme:
    await get_project(session, actor, project_id, Access.EDIT)
    content = _clean(settings, data.content)
    if await _by_filename(session, project_id, data.filename):
        raise ApiError(409, "readme_exists", f"{data.filename} already exists in this project")
    action = "project.readme_added"
    return await _add(session, actor, project_id, data.filename, content, source, action, ip)


async def upload_readme(
    session: AsyncSession,
    settings: Settings,
    actor: Principal,
    project_id: uuid.UUID,
    file: UploadFile,
    ip: str | None,
) -> ProjectReadme:
    await get_project(session, actor, project_id, Access.EDIT)
    data = await file.read(_max_bytes(settings) + 1)
    if len(data) > _max_bytes(settings):
        raise ApiError(413, "readme_too_large", f"README exceeds {settings.readme_max_kb} KB")
    try:
        body = ReadmeCreate(filename=file.filename or "", content=_decode(data))
    except ValidationError as exc:
        raise ApiError(415, "readme_filename", "upload a .md or .markdown file with a simple name") from exc
    return await create_readme(session, settings, actor, project_id, body, ip, ReadmeSource.UPLOAD)


async def update_readme(
    session: AsyncSession,
    settings: Settings,
    actor: Principal,
    project_id: uuid.UUID,
    readme_id: uuid.UUID,
    data: ReadmeUpdate,
    ip: str | None,
) -> ProjectReadme:
    await get_project(session, actor, project_id, Access.EDIT)
    readme = await _find(session, project_id, readme_id)
    if readme.version != data.version:
        raise _conflict()
    readme.content = _clean(settings, data.content)
    readme.source = ReadmeSource.MANUAL  # an edited file is no longer synced from the repository
    _audit(session, actor, "project.readme_updated", readme, ip)
    try:
        await session.commit()
    except StaleDataError as exc:
        raise _conflict() from exc
    return readme


async def delete_readme(
    session: AsyncSession, actor: Principal, project_id: uuid.UUID, readme_id: uuid.UUID, ip: str | None
) -> None:
    await get_project(session, actor, project_id, Access.EDIT)
    readme = await _find(session, project_id, readme_id)
    _audit(session, actor, "project.readme_deleted", readme, ip)
    await session.delete(readme)
    try:
        await session.commit()
    except StaleDataError as exc:
        raise _conflict() from exc


async def sync_repository_readme(session: AsyncSession, settings: Settings, project_id: uuid.UUID, data: bytes) -> None:
    """Keep ``README.md`` matching the repository; edited and uploaded files are left alone."""
    try:
        content = _clean(settings, _decode(data))
        readme = await _by_filename(session, project_id, IMPORT_FILENAME)
        action = "project.readme_synced"
        if readme is None:
            await _add(session, None, project_id, IMPORT_FILENAME, content, ReadmeSource.GITHUB, action, None)
        elif readme.source == ReadmeSource.GITHUB and readme.content != content:
            readme.content = content
            _audit(session, None, action, readme, None)
            await session.commit()
    except ApiError as exc:
        log.warning("could not sync the README of project %s: %s", project_id, exc.detail)
    except StaleDataError:  # changed while being synced; the next refresh reads it again
        await session.rollback()


async def import_readme(
    session: AsyncSession,
    settings: Settings,
    limiter: SlidingWindowLimiter,
    actor: Principal,
    project_id: uuid.UUID,
    overwrite: bool,
    ip: str | None,
) -> ProjectReadme:
    """Copy the repository's public README into the project as ``README.md``."""
    project, _ = await get_project(session, actor, project_id, Access.EDIT)

    async def existing_if_allowed() -> ProjectReadme | None:
        found = await _by_filename(session, project_id, IMPORT_FILENAME)
        if found is not None and not overwrite:
            raise ApiError(409, "readme_exists", f"{found.filename} already exists; choose to replace it")
        return found

    await existing_if_allowed()
    if (wait := limiter.hit(str(actor.user_id), settings.github_imports_per_minute)) is not None:
        raise ApiError(429, "too_many_imports", "too many imports", headers={"Retry-After": str(int(wait))})
    repository = github.parse_repo_url(project.github_url)
    await session.commit()  # release the database connection while waiting on GitHub
    data = await github.fetch_readme(repository, timeout_s=settings.github_timeout_s, max_bytes=_max_bytes(settings))
    content = _clean(settings, _decode(data))
    # Access and the target file are read again: both may have changed during the download.
    session.expunge_all()
    await get_project(session, actor, project_id, Access.EDIT)
    readme = await existing_if_allowed()
    action = "project.readme_imported"
    if readme is None:
        return await _add(session, actor, project_id, IMPORT_FILENAME, content, ReadmeSource.GITHUB, action, ip)
    readme.content, readme.source = content, ReadmeSource.GITHUB
    _audit(session, actor, action, readme, ip)
    try:
        await session.commit()
    except StaleDataError as exc:
        raise _conflict() from exc
    return readme
