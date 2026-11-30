"""Projects, their access rules and sharing."""

import uuid
from collections.abc import Sequence
from enum import IntEnum

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import ApiError

from app.core.deps import Principal
from app.db.models import Permission, Project, ProjectMember, User, Visibility
from app.modules.audit import service as audit
from app.modules.projects.schemas import MemberOut, MemberSet, ProjectCreate, ProjectOut, ProjectUpdate

SCOPES = ("all", "mine", "shared")


class Access(IntEnum):
    VIEW = 1
    EDIT = 2
    MANAGE = 3


def access_level(actor: Principal, project: Project, permission: str | None) -> Access | None:
    """The single source of truth for what ``actor`` may do with ``project``."""
    if actor.is_admin or project.owner_id == actor.user_id:
        return Access.MANAGE
    if permission == Permission.EDIT:
        return Access.EDIT
    if permission == Permission.VIEW or project.visibility == Visibility.STAFF:
        return Access.VIEW
    return None


async def get_project(
    session: AsyncSession, actor: Principal, project_id: uuid.UUID, need: Access = Access.VIEW
) -> tuple[Project, Access]:
    project = await session.get(Project, project_id)
    access = None
    if project is not None:
        member = await session.get(ProjectMember, (project_id, actor.user_id))
        access = access_level(actor, project, member.permission if member else None)
    if access is None:
        raise ApiError(404, "project_not_found", "project not found")
    if access < need:
        raise ApiError(403, "project_forbidden", f"you need {need.name.lower()} access to this project")
    return project, access


def serialize(project: Project, access: Access) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        owner_id=project.owner_id,
        owner_email=project.owner.email,
        name=project.name,
        description=project.description,
        github_url=project.github_url,
        visibility=project.visibility,
        access=access.name.lower(),
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


async def list_projects(
    session: AsyncSession, actor: Principal, *, query: str | None, scope: str, page: int, size: int
) -> tuple[list[ProjectOut], int]:
    mine = Project.owner_id == actor.user_id
    reachable = or_(
        Project.visibility == Visibility.STAFF,
        Project.id.in_(select(ProjectMember.project_id).where(ProjectMember.user_id == actor.user_id)),
    )
    stmt = select(Project)
    if scope == "mine":
        stmt = stmt.where(mine)
    elif scope == "shared":
        stmt = stmt.where(~mine, reachable)
    elif not actor.is_admin:
        stmt = stmt.where(or_(mine, reachable))
    if query:
        needle = query.lower()
        stmt = stmt.where(
            or_(
                func.lower(Project.name).contains(needle, autoescape=True),
                func.lower(Project.description).contains(needle, autoescape=True),
            )
        )
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    projects = (
        await session.scalars(
            stmt.order_by(Project.updated_at.desc(), Project.name, Project.id).offset((page - 1) * size).limit(size)
        )
    ).all()
    permissions = dict(
        (
            await session.execute(
                select(ProjectMember.project_id, ProjectMember.permission).where(
                    ProjectMember.user_id == actor.user_id,
                    ProjectMember.project_id.in_([p.id for p in projects]),
                )
            )
        ).all()
    )
    return [serialize(p, access_level(actor, p, permissions.get(p.id))) for p in projects], total or 0


def _duplicate_name() -> ApiError:
    return ApiError(409, "project_exists", "the owner already has a project with this name")


async def create_project(session: AsyncSession, actor: Principal, data: ProjectCreate, ip: str | None) -> Project:
    project = Project(owner=await session.get(User, actor.user_id), **data.model_dump())
    session.add(project)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise _duplicate_name() from exc
    audit.record(
        session,
        actor.user_id,
        "project.created",
        target_type="project",
        target_id=project.id,
        details={"name": project.name, "github_url": project.github_url, "visibility": project.visibility},
        ip=ip,
    )
    await session.commit()
    return project


async def update_project(
    session: AsyncSession, actor: Principal, project_id: uuid.UUID, patch: ProjectUpdate, ip: str | None
) -> tuple[Project, Access]:
    changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
    need = Access.MANAGE if "visibility" in changes else Access.EDIT
    project, access = await get_project(session, actor, project_id, need)
    for field, value in changes.items():
        setattr(project, field, value)
    audit.record(
        session,
        actor.user_id,
        "project.updated",
        target_type="project",
        target_id=project.id,
        details=changes,
        ip=ip,
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        raise _duplicate_name() from exc
    return project, access


async def delete_project(session: AsyncSession, actor: Principal, project_id: uuid.UUID, ip: str | None) -> None:
    project, _ = await get_project(session, actor, project_id, Access.MANAGE)
    audit.record(
        session,
        actor.user_id,
        "project.deleted",
        target_type="project",
        target_id=project.id,
        details={"name": project.name, "owner_id": str(project.owner_id)},
        ip=ip,
    )
    await session.delete(project)
    await session.commit()


def _member_out(member: ProjectMember) -> MemberOut:
    return MemberOut(
        user_id=member.user_id,
        email=member.user.email,
        full_name=member.user.full_name,
        permission=member.permission,
        created_at=member.created_at,
    )


async def _members(session: AsyncSession, project_id: uuid.UUID) -> list[MemberOut]:
    rows: Sequence[ProjectMember] = (
        await session.scalars(
            select(ProjectMember)
            .join(User, User.id == ProjectMember.user_id)
            .where(ProjectMember.project_id == project_id)
            .order_by(User.email)
        )
    ).all()
    return [_member_out(m) for m in rows]


async def list_members(session: AsyncSession, actor: Principal, project_id: uuid.UUID) -> list[MemberOut]:
    await get_project(session, actor, project_id, Access.MANAGE)
    return await _members(session, project_id)


async def set_member(
    session: AsyncSession, actor: Principal, project_id: uuid.UUID, data: MemberSet, ip: str | None
) -> list[MemberOut]:
    project, _ = await get_project(session, actor, project_id, Access.MANAGE)
    user = await session.scalar(
        select(User).where(User.email == data.email.lower(), User.is_active, User.deleted_at.is_(None))
    )
    if user is None:
        raise ApiError(404, "user_not_found", "no active user has this email")
    if user.id == project.owner_id:
        raise ApiError(409, "owner_member", "the owner already has full access")
    member = await session.get(ProjectMember, (project_id, user.id))
    if member is None:
        session.add(ProjectMember(project_id=project_id, user=user, permission=data.permission))
    else:
        member.permission = data.permission
    audit.record(
        session,
        actor.user_id,
        "project.member_set",
        target_type="project",
        target_id=project_id,
        details={"user_id": str(user.id), "email": user.email, "permission": data.permission},
        ip=ip,
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        raise ApiError(409, "share_conflict", "sharing changed at the same time; try again") from exc
    return await _members(session, project_id)


async def remove_member(
    session: AsyncSession, actor: Principal, project_id: uuid.UUID, user_id: uuid.UUID, ip: str | None
) -> list[MemberOut]:
    await get_project(session, actor, project_id, Access.MANAGE)
    member = await session.get(ProjectMember, (project_id, user_id))
    if member is None:
        raise ApiError(404, "member_not_found", "this user is not a member of the project")
    audit.record(
        session,
        actor.user_id,
        "project.member_removed",
        target_type="project",
        target_id=project_id,
        details={"user_id": str(user_id), "email": member.user.email},
        ip=ip,
    )
    await session.delete(member)
    await session.commit()
    return await _members(session, project_id)
