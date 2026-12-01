import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, UploadFile

from app.core.config import Settings
from app.core.deps import Admin, CurrentUser, Db, client_ip, get_settings_dep
from app.core.types import Page, Paged, PageSize
from app.modules.projects import activity, readmes, service
from app.modules.projects.schemas import (
    ActivityOverview,
    MemberOut,
    MemberSet,
    ProjectActivityOut,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    ReadmeCreate,
    ReadmeImport,
    ReadmeOut,
    ReadmeSummary,
    ReadmeUpdate,
)

router = APIRouter(prefix="/projects", tags=["projects"])
admin_router = APIRouter(prefix="/admin/project-activity", tags=["admin: projects"])

AppSettings = Annotated[Settings, Depends(get_settings_dep)]


@router.get("", response_model=Paged[ProjectOut])
async def list_projects(
    session: Db,
    principal: CurrentUser,
    q: Annotated[str, Query(max_length=100)] = "",
    scope: Literal["all", "mine", "shared"] = "all",
    page: Page = 1,
    size: PageSize = 25,
):
    items, total = await service.list_projects(session, principal, query=q or None, scope=scope, page=page, size=size)
    return Paged[ProjectOut](items=items, total=total, page=page, size=size)


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectCreate, request: Request, session: Db, principal: CurrentUser):
    project = await service.create_project(session, principal, body, client_ip(request))
    return service.serialize(project, service.Access.MANAGE)


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project_id: uuid.UUID, session: Db, principal: CurrentUser):
    return service.serialize(*await service.get_project(session, principal, project_id))


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: uuid.UUID, body: ProjectUpdate, request: Request, session: Db, principal: CurrentUser
):
    return service.serialize(*await service.update_project(session, principal, project_id, body, client_ip(request)))


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: uuid.UUID, request: Request, session: Db, principal: CurrentUser):
    await service.delete_project(session, principal, project_id, client_ip(request))


@router.get("/{project_id}/members", response_model=list[MemberOut])
async def list_members(project_id: uuid.UUID, session: Db, principal: CurrentUser):
    return await service.list_members(session, principal, project_id)


@router.put("/{project_id}/members", response_model=list[MemberOut])
async def set_member(project_id: uuid.UUID, body: MemberSet, request: Request, session: Db, principal: CurrentUser):
    return await service.set_member(session, principal, project_id, body, client_ip(request))


@router.delete("/{project_id}/members/{user_id}", response_model=list[MemberOut])
async def remove_member(
    project_id: uuid.UUID, user_id: uuid.UUID, request: Request, session: Db, principal: CurrentUser
):
    return await service.remove_member(session, principal, project_id, user_id, client_ip(request))


@router.get("/{project_id}/readmes", response_model=list[ReadmeSummary])
async def list_readmes(project_id: uuid.UUID, session: Db, principal: CurrentUser):
    return await readmes.list_readmes(session, principal, project_id)


@router.post("/{project_id}/readmes", response_model=ReadmeOut, status_code=201)
async def create_readme(
    project_id: uuid.UUID,
    body: ReadmeCreate,
    request: Request,
    session: Db,
    principal: CurrentUser,
    settings: AppSettings,
):
    return await readmes.create_readme(session, settings, principal, project_id, body, client_ip(request))


@router.post("/{project_id}/readmes/upload", response_model=ReadmeOut, status_code=201)
async def upload_readme(
    project_id: uuid.UUID,
    file: UploadFile,
    request: Request,
    session: Db,
    principal: CurrentUser,
    settings: AppSettings,
):
    return await readmes.upload_readme(session, settings, principal, project_id, file, client_ip(request))


@router.post("/{project_id}/readmes/import", response_model=ReadmeOut)
async def import_readme(
    project_id: uuid.UUID,
    body: ReadmeImport,
    request: Request,
    session: Db,
    principal: CurrentUser,
    settings: AppSettings,
):
    return await readmes.import_readme(
        session,
        settings,
        request.app.state.github_import_limiter,
        principal,
        project_id,
        body.overwrite,
        client_ip(request),
    )


@router.get("/{project_id}/readmes/{readme_id}", response_model=ReadmeOut)
async def get_readme(project_id: uuid.UUID, readme_id: uuid.UUID, session: Db, principal: CurrentUser):
    return await readmes.get_readme(session, principal, project_id, readme_id)


@router.put("/{project_id}/readmes/{readme_id}", response_model=ReadmeOut)
async def update_readme(
    project_id: uuid.UUID,
    readme_id: uuid.UUID,
    body: ReadmeUpdate,
    request: Request,
    session: Db,
    principal: CurrentUser,
    settings: AppSettings,
):
    return await readmes.update_readme(session, settings, principal, project_id, readme_id, body, client_ip(request))


@router.delete("/{project_id}/readmes/{readme_id}", status_code=204)
async def delete_readme(
    project_id: uuid.UUID, readme_id: uuid.UUID, request: Request, session: Db, principal: CurrentUser
):
    await readmes.delete_readme(session, principal, project_id, readme_id, client_ip(request))


@router.get("/{project_id}/activity", response_model=ProjectActivityOut)
async def get_activity(project_id: uuid.UUID, session: Db, principal: CurrentUser):
    return await activity.get_activity(session, principal, project_id)


@router.post("/{project_id}/activity/refresh", response_model=ProjectActivityOut)
async def refresh_activity(
    project_id: uuid.UUID, request: Request, session: Db, principal: CurrentUser, settings: AppSettings
):
    return await activity.refresh(
        session,
        settings,
        request.app.state.activity_limiter,
        request.app.state.activity_locks,
        principal,
        project_id,
        client_ip(request),
    )


@admin_router.get("", response_model=ActivityOverview)
async def activity_overview(
    session: Db,
    _: Admin,
    inactive_days: Annotated[int, Query(ge=1, le=3650)] = activity.DEFAULT_INACTIVE_DAYS,
    inactive_only: bool = False,
):
    return await activity.overview(session, inactive_days=inactive_days, inactive_only=inactive_only)
