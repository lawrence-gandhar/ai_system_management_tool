import uuid
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request, Response
from voice_plugin_sdk import PROVIDER_BACKENDS, SERVICE_UNITS, SERVICES

from app.core.deps import Db, client_ip
from app.modules.api_keys import service as keys
from app.modules.models import service as models
from app.modules.models.catalog import catalog_by_task, load_catalog
from app.modules.models.schemas import ModelCreate
from app.modules.plugins import service as plugins
from app.modules.projects import activity
from app.modules.usage.service import quota_status
from app.modules.users import service as users
from app.modules.users.schemas import GrantIn, PasswordReset, QuotaIn, RateLimitIn, UserCreate, UserUpdate
from portal_ui.deps import PortalAdmin
from portal_ui.rendering import PortalRoute, flash, render

router = APIRouter(prefix="/portal", route_class=PortalRoute, include_in_schema=False)


async def _models_table(request: Request, session: Db) -> Response:
    listing = await models.list_models(session, None, None)
    rows = await models.with_loaded_flags(session, request.app.state.runtimes, listing)
    return render(request, "partials/models_table.html", models=rows, busy=any(m.status == "downloading" for m in rows))


@router.get("/models")
async def models_page(request: Request, session: Db, principal: PortalAdmin):
    tasks = sorted(request.app.state.runtimes.available_tasks())
    catalog = {t: {prov: sorted(b) for prov, b in PROVIDER_BACKENDS[t].items()} for t in tasks}
    suggestions = catalog_by_task(load_catalog(request.app.state.settings.model_catalog_file), set(tasks))
    return render(
        request, "models.html", principal=principal, installed_tasks=tasks, catalog=catalog, suggestions=suggestions
    )


@router.get("/models/table")
async def models_table(request: Request, session: Db, _: PortalAdmin):
    await request.app.state.model_sync.run(force=True)
    return await _models_table(request, session)


@router.post("/models/sync")
async def sync_models(request: Request, session: Db, _: PortalAdmin):
    await request.app.state.model_sync.run(force=True)
    return await _models_table(request, session)


@router.post("/models")
async def register_model(
    request: Request,
    session: Db,
    admin: PortalAdmin,
    name: Annotated[str, Form()],
    task: Annotated[str, Form()],
    provider: Annotated[str, Form()],
    backend: Annotated[str, Form()],
    source_ref: Annotated[str, Form()] = "",
    repository_url: Annotated[str, Form()] = "",
):
    body = ModelCreate(
        name=name,
        task=task,
        provider=provider,
        backend=backend,
        source_ref=source_ref or None,
        repository_url=repository_url or None,
    )
    await models.register_model(session, request.app.state.runtimes, admin.user_id, body, client_ip(request))
    return await _models_table(request, session)


@router.post("/models/{model_id}/{action}")
async def model_action(model_id: int, action: str, request: Request, session: Db, admin: PortalAdmin):
    state, ip = request.app.state, client_ip(request)
    match action:
        case "download":
            await models.start_download(session, state.jobs, state.runtimes, admin.user_id, model_id, ip)
        case "load":
            await models.load_model(session, state.runtimes, admin.user_id, model_id, ip)
        case "unload":
            await models.unload_model(session, state.runtimes, admin.user_id, model_id, ip)
        case "default":
            await models.set_default(session, admin.user_id, model_id, ip)
        case _:
            return flash(request, "unknown action")
    return await _models_table(request, session)


@router.delete("/models/{model_id}")
async def delete_model(model_id: int, request: Request, session: Db, admin: PortalAdmin, purge: bool = False):
    await models.delete_model(session, request.app.state.runtimes, admin.user_id, model_id, purge, client_ip(request))
    return await _models_table(request, session)


@router.get("/activity")
async def activity_page(request: Request, principal: PortalAdmin):
    return render(request, "activity.html", principal=principal, inactive_days=activity.DEFAULT_INACTIVE_DAYS)


@router.get("/activity/results")
async def activity_results(
    request: Request,
    session: Db,
    _: PortalAdmin,
    inactive_days: Annotated[int, Query(ge=1, le=3650)] = activity.DEFAULT_INACTIVE_DAYS,
    inactive_only: bool = False,
):
    result = await activity.overview(session, inactive_days=inactive_days, inactive_only=inactive_only)
    return render(request, "partials/activity_results.html", overview=result)


@router.get("/users")
async def users_page(request: Request, principal: PortalAdmin):
    return render(request, "users.html", principal=principal)


@router.get("/users/table")
async def users_table(
    request: Request,
    session: Db,
    _: PortalAdmin,
    q: Annotated[str, Query(max_length=100)] = "",
    status: Annotated[str, Query(pattern="^(|active|inactive|deleted)$")] = "",
    page: int = Query(1, ge=1),
):
    rows, total = await users.list_users(session, query=q or None, role=None, status=status or None, page=page, size=25)
    return render(request, "partials/users_table.html", users=rows, total=total, page=page, size=25)


@router.post("/users")
async def create_user(
    request: Request,
    session: Db,
    admin: PortalAdmin,
    email: Annotated[str, Form()],
    full_name: Annotated[str, Form()],
    role: Annotated[str, Form()],
    password: Annotated[str, Form()],
):
    body = UserCreate(email=email, full_name=full_name, role=role, password=password)
    user = await users.create_user(
        session,
        admin.user_id,
        email=body.email,
        full_name=body.full_name,
        role=body.role,
        password=body.password,
        ip=client_ip(request),
    )
    return Response(status_code=200, headers={"HX-Redirect": f"/portal/users/{user.id}"})


@router.get("/users/{user_id}")
async def user_detail(user_id: uuid.UUID, request: Request, session: Db, principal: PortalAdmin):
    user = await users.get_user(session, user_id)
    granted = {g.service: g for g in await users.get_grants(session, user_id)}
    quotas = {q.service: q for q in await quota_status(session, user_id)}
    available = await models.list_models(session, None, "downloaded")
    return render(
        request,
        "user_detail.html",
        principal=principal,
        user=user,
        granted=granted,
        quotas=quotas,
        models=available,
        services=SERVICES,
        units=SERVICE_UNITS,
        keys=await keys.list_keys(session, user_id),
    )


@router.post("/users/{user_id}/profile")
async def update_profile(
    user_id: uuid.UUID,
    request: Request,
    session: Db,
    admin: PortalAdmin,
    email: Annotated[str, Form()],
    full_name: Annotated[str, Form()],
    role: Annotated[str, Form()],
    is_active: Annotated[bool, Form()] = False,
):
    patch = UserUpdate(email=email, full_name=full_name, role=role, is_active=is_active)
    await users.update_user(session, admin.user_id, user_id, patch, client_ip(request))
    return flash(request, "Profile updated", "ok")


@router.delete("/users/{user_id}")
async def delete_user(user_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin):
    await users.delete_user_permanently(session, admin.user_id, user_id, client_ip(request))
    return Response(status_code=200, headers={"HX-Redirect": "/portal/users"})


@router.post("/users/{user_id}/soft-delete")
async def soft_delete_user(user_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin):
    await users.soft_delete_user(session, admin.user_id, user_id, client_ip(request))
    return Response(status_code=200, headers={"HX-Redirect": f"/portal/users/{user_id}"})


@router.post("/users/{user_id}/restore")
async def restore_user(user_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin):
    await users.restore_user(session, admin.user_id, user_id, client_ip(request))
    return Response(status_code=200, headers={"HX-Redirect": f"/portal/users/{user_id}"})


@router.post("/users/{user_id}/password")
async def reset_password(
    user_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin, password: Annotated[str, Form()]
):
    await users.reset_password(
        session, admin.user_id, user_id, PasswordReset(password=password).password, client_ip(request)
    )
    return flash(request, "Password reset; the user must change it at next login", "ok")


@router.post("/users/{user_id}/unlock")
async def unlock(user_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin):
    await users.unlock_user(session, admin.user_id, user_id, client_ip(request))
    return flash(request, "Account unlocked", "ok")


@router.post("/users/{user_id}/rate-limit")
async def rate_limit(
    user_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin, rpm: Annotated[str, Form()] = ""
):
    body = RateLimitIn(rpm=int(rpm) if rpm.strip() else None)
    await users.set_rate_limit(session, admin.user_id, user_id, body.rpm, client_ip(request))
    return flash(request, "Rate limit updated", "ok")


@router.post("/users/{user_id}/grants")
async def set_grants(user_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin):
    form = await request.form()
    grants = [
        GrantIn(
            service=service,
            all_models=f"all_{service}" in form,
            model_ids=[int(v) for v in form.getlist(f"models_{service}")],
        )
        for service in SERVICES
        if f"svc_{service}" in form
    ]
    await users.set_grants(session, admin.user_id, user_id, grants, client_ip(request))
    return flash(request, "Access updated", "ok")


@router.post("/users/{user_id}/quotas")
async def set_quotas(user_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin):
    form = await request.form()
    quotas = [
        QuotaIn(
            service=service, unit=str(form.get(f"unit_{service}")), monthly_limit=int(str(form[f"limit_{service}"]))
        )
        for service in SERVICES
        if str(form.get(f"limit_{service}", "")).strip()
    ]
    await users.set_quotas(session, admin.user_id, user_id, quotas, client_ip(request))
    return flash(request, "Quotas updated", "ok")


@router.delete("/users/{user_id}/keys/{key_id}")
async def revoke_user_key(user_id: uuid.UUID, key_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin):
    await keys.revoke_key(session, admin, key_id, client_ip(request))
    return render(
        request, "partials/keys_table.html", keys=await keys.list_keys(session, user_id), mine=False, owner_id=user_id
    )


@router.delete("/users/{user_id}/keys/{key_id}/permanent")
async def delete_user_key(user_id: uuid.UUID, key_id: uuid.UUID, request: Request, session: Db, admin: PortalAdmin):
    await keys.delete_key(session, admin, key_id, client_ip(request))
    return render(
        request, "partials/keys_table.html", keys=await keys.list_keys(session, user_id), mine=False, owner_id=user_id
    )


@router.get("/plugins")
async def plugins_page(request: Request, principal: PortalAdmin):
    return render(request, "plugins.html", principal=principal, plugins=plugins.listing(request.app.state.plugins))


@router.post("/plugins/{name}")
async def toggle_plugin(
    name: str, request: Request, session: Db, admin: PortalAdmin, enabled: Annotated[bool, Form()] = False
):
    await plugins.set_enabled(session, request.app.state.plugins, admin.user_id, name, enabled, client_ip(request))
    return flash(request, f"{name} {'enabled' if enabled else 'disabled'}", "ok")
