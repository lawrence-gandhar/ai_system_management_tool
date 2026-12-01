import uuid
from typing import Annotated

import anyio.to_thread
from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from markupsafe import Markup

from app.core.config import Settings
from app.core.deps import Db, Principal, client_ip, get_settings_dep
from app.modules.projects import activity, markdown, readmes, service
from app.modules.projects.schemas import MemberSet, ProjectCreate, ProjectUpdate, ReadmeCreate, ReadmeUpdate
from portal_ui.deps import PortalUser
from portal_ui.rendering import PortalRoute, flash, render

router = APIRouter(prefix="/portal/projects", route_class=PortalRoute, include_in_schema=False)

PAGE_SIZE = 25
AppSettings = Annotated[Settings, Depends(get_settings_dep)]


def _redirect(url: str) -> Response:
    return Response(status_code=200, headers={"HX-Redirect": url})


def _project_url(project_id: uuid.UUID) -> str:
    return f"/portal/projects/{project_id}"


def _readme_url(project_id: uuid.UUID, readme_id: uuid.UUID) -> str:
    return f"{_project_url(project_id)}/readmes/{readme_id}"


async def _markdown_html(text: str) -> Markup:
    return await anyio.to_thread.run_sync(markdown.render, text)


@router.get("")
async def projects_page(request: Request, principal: PortalUser):
    return render(request, "projects.html", principal=principal)


@router.get("/table")
async def projects_table(
    request: Request,
    session: Db,
    principal: PortalUser,
    q: Annotated[str, Query(max_length=100)] = "",
    scope: Annotated[str, Query(pattern=f"^({'|'.join(service.SCOPES)})$")] = "all",
    page: int = Query(1, ge=1),
):
    items, total = await service.list_projects(
        session, principal, query=q or None, scope=scope, page=page, size=PAGE_SIZE
    )
    return render(request, "partials/projects_table.html", projects=items, total=total, page=page, size=PAGE_SIZE)


@router.post("")
async def create_project(
    request: Request,
    session: Db,
    principal: PortalUser,
    name: Annotated[str, Form()],
    github_url: Annotated[str, Form()],
    description: Annotated[str, Form()] = "",
):
    body = ProjectCreate(name=name, github_url=github_url, description=description)
    project = await service.create_project(session, principal, body, client_ip(request))
    return _redirect(_project_url(project.id))


@router.get("/{project_id}")
async def project_page(project_id: uuid.UUID, request: Request, session: Db, principal: PortalUser):
    project, access = await service.get_project(session, principal, project_id)
    members = await service.list_members(session, principal, project_id) if access >= service.Access.MANAGE else []
    files = await readmes.list_readmes(session, principal, project_id)
    featured = await readmes.featured_readme(session, principal, project_id)
    return render(
        request,
        "project_detail.html",
        principal=principal,
        project=service.serialize(project, access),
        readmes=files,
        featured=featured,
        featured_html=await _markdown_html(featured.content) if featured else None,
        members=members,
        activity=await activity.get_activity(session, principal, project_id),
    )


@router.post("/{project_id}/details")
async def update_details(
    project_id: uuid.UUID,
    request: Request,
    session: Db,
    principal: PortalUser,
    name: Annotated[str, Form()],
    github_url: Annotated[str, Form()],
    description: Annotated[str, Form()] = "",
):
    patch = ProjectUpdate(name=name, github_url=github_url, description=description)
    await service.update_project(session, principal, project_id, patch, client_ip(request))
    return _redirect(_project_url(project_id))


@router.post("/{project_id}/visibility")
async def update_visibility(
    project_id: uuid.UUID,
    request: Request,
    session: Db,
    principal: PortalUser,
    visibility: Annotated[str, Form()],
):
    patch = ProjectUpdate(visibility=visibility)
    await service.update_project(session, principal, project_id, patch, client_ip(request))
    return flash(request, "Visibility updated", "ok")


@router.delete("/{project_id}")
async def delete_project(project_id: uuid.UUID, request: Request, session: Db, principal: PortalUser):
    await service.delete_project(session, principal, project_id, client_ip(request))
    return _redirect("/portal/projects")


def _members_table(request: Request, project_id: uuid.UUID, members: list):
    return render(request, "partials/project_members.html", project_id=project_id, members=members)


@router.post("/{project_id}/members")
async def set_member(
    project_id: uuid.UUID,
    request: Request,
    session: Db,
    principal: PortalUser,
    email: Annotated[str, Form()],
    permission: Annotated[str, Form()],
):
    body = MemberSet(email=email, permission=permission)
    members = await service.set_member(session, principal, project_id, body, client_ip(request))
    return _members_table(request, project_id, members)


@router.delete("/{project_id}/members/{user_id}")
async def remove_member(
    project_id: uuid.UUID, user_id: uuid.UUID, request: Request, session: Db, principal: PortalUser
):
    members = await service.remove_member(session, principal, project_id, user_id, client_ip(request))
    return _members_table(request, project_id, members)


@router.post("/{project_id}/readmes")
async def create_readme(
    project_id: uuid.UUID,
    request: Request,
    session: Db,
    principal: PortalUser,
    settings: AppSettings,
    filename: Annotated[str, Form()],
    content: Annotated[str, Form()],
):
    body = ReadmeCreate(filename=filename, content=content)
    readme = await readmes.create_readme(session, settings, principal, project_id, body, client_ip(request))
    return _redirect(_readme_url(project_id, readme.id))


@router.post("/{project_id}/readmes/upload")
async def upload_readme(
    project_id: uuid.UUID,
    request: Request,
    session: Db,
    principal: PortalUser,
    settings: AppSettings,
    file: Annotated[UploadFile, File()],
):
    readme = await readmes.upload_readme(session, settings, principal, project_id, file, client_ip(request))
    return _redirect(_readme_url(project_id, readme.id))


@router.post("/{project_id}/readmes/import")
async def import_readme(
    project_id: uuid.UUID,
    request: Request,
    session: Db,
    principal: PortalUser,
    settings: AppSettings,
    overwrite: Annotated[bool, Form()] = False,
):
    readme = await readmes.import_readme(
        session,
        settings,
        request.app.state.github_import_limiter,
        principal,
        project_id,
        overwrite,
        client_ip(request),
    )
    return _redirect(_readme_url(project_id, readme.id))


async def _readme_page(
    request: Request, session: Db, principal: Principal, project_id: uuid.UUID, readme_id: uuid.UUID
):
    project, access = await service.get_project(session, principal, project_id)
    readme = await readmes.get_readme(session, principal, project_id, readme_id)
    return render(
        request,
        "project_readme.html",
        principal=principal,
        project=service.serialize(project, access),
        readme=readme,
        html=await _markdown_html(readme.content),
    )


@router.get("/{project_id}/readmes/{readme_id}")
async def readme_page(
    project_id: uuid.UUID, readme_id: uuid.UUID, request: Request, session: Db, principal: PortalUser
):
    return await _readme_page(request, session, principal, project_id, readme_id)


@router.post("/{project_id}/readmes/{readme_id}")
async def update_readme(
    project_id: uuid.UUID,
    readme_id: uuid.UUID,
    request: Request,
    session: Db,
    principal: PortalUser,
    settings: AppSettings,
    content: Annotated[str, Form()],
    version: Annotated[int, Form()],
):
    body = ReadmeUpdate(content=content, version=version)
    await readmes.update_readme(session, settings, principal, project_id, readme_id, body, client_ip(request))
    return _redirect(_readme_url(project_id, readme_id))


@router.delete("/{project_id}/readmes/{readme_id}")
async def delete_readme(
    project_id: uuid.UUID, readme_id: uuid.UUID, request: Request, session: Db, principal: PortalUser
):
    await readmes.delete_readme(session, principal, project_id, readme_id, client_ip(request))
    return _redirect(_project_url(project_id))


@router.post("/{project_id}/activity/refresh")
async def refresh_activity(
    project_id: uuid.UUID, request: Request, session: Db, principal: PortalUser, settings: AppSettings
):
    await activity.refresh(
        session,
        settings,
        request.app.state.activity_limiter,
        request.app.state.activity_locks,
        principal,
        project_id,
        client_ip(request),
    )
    return _redirect(_project_url(project_id))  # the README on the page may have changed too
