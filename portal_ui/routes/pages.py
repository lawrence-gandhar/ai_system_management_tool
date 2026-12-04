import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import ValidationError
from voice_plugin_sdk import SERVICES, ApiError

from app.core.config import Settings
from app.core.deps import Db, client_ip, get_settings_dep
from app.modules.api_keys import service as keys
from app.modules.api_keys.schemas import ApiKeyCreate
from app.modules.auth import service as auth
from app.modules.auth.schemas import ChangePasswordRequest, LoginRequest
from app.modules.models import service as models
from app.modules.usage import analytics
from app.modules.usage.analytics import Filters
from app.modules.usage.service import quota_status
from app.modules.users.service import get_grants
from portal_ui.deps import PortalUser, PortalUserPending
from portal_ui.rendering import PortalRoute, render

router = APIRouter(prefix="/portal", route_class=PortalRoute, include_in_schema=False)


@router.get("/login")
async def login_page(request: Request):
    return render(request, "login.html", error=None)


@router.post("/login")
async def login(
    request: Request,
    session: Db,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    settings: Settings = Depends(get_settings_dep),
):
    try:
        credentials = LoginRequest(email=email, password=password)
        user, token = await auth.authenticate(
            session,
            settings,
            request.app.state.login_limiter,
            credentials.email,
            credentials.password,
            client_ip(request),
        )
    except ApiError as exc:
        return render(request, "login.html", error=str(exc.detail))
    except ValidationError:
        return render(request, "login.html", error="invalid email or password")
    response = RedirectResponse("/portal/password" if user.must_change_password else "/portal/", status_code=303)
    auth.set_session_cookies(response, settings, token)
    return response


@router.post("/logout")
async def logout():
    response = Response(status_code=200, headers={"HX-Redirect": "/portal/login"})
    auth.clear_session_cookies(response)
    return response


@router.get("/password")
async def password_page(request: Request, principal: PortalUserPending):
    return render(request, "password.html", principal=principal)


@router.post("/password")
async def change_password(
    request: Request,
    session: Db,
    principal: PortalUserPending,
    current_password: Annotated[str, Form()],
    new_password: Annotated[str, Form()],
    settings: Settings = Depends(get_settings_dep),
):
    body = ChangePasswordRequest(current_password=current_password, new_password=new_password)
    token = await auth.change_password(
        session, settings, principal.user_id, body.current_password, body.new_password, client_ip(request)
    )
    response = Response(status_code=200, headers={"HX-Redirect": "/portal/"})
    auth.set_session_cookies(response, settings, token)
    return response


@router.get("/")
async def dashboard(request: Request, session: Db, principal: PortalUser):
    await request.app.state.model_sync.run()
    filters = Filters(user_id=principal.user_id)
    return render(
        request,
        "dashboard.html",
        principal=principal,
        summary=await analytics.summary(session, filters),
        quotas=await quota_status(session, principal.user_id),
        models=await models.available_models(session, principal),
    )


async def _keys_table(request: Request, session: Db, principal, **extra):
    return render(
        request, "partials/keys_table.html", keys=await keys.list_keys(session, principal.user_id), mine=True, **extra
    )


@router.get("/keys")
async def keys_page(request: Request, session: Db, principal: PortalUser):
    granted = (
        list(SERVICES)
        if principal.is_admin
        else [g.service for g in await get_grants(session, principal.user_id)]
    )
    await request.app.state.model_sync.run()
    started = await models.started_models(session, request.app.state.runtimes, principal)
    return render(
        request,
        "keys.html",
        principal=principal,
        services=granted,
        started={s: [{"id": m.id, "name": m.name} for m in started if m.task == s] for s in granted},
        keys=await keys.list_keys(session, principal.user_id),
        mine=True,
    )


@router.post("/keys")
async def create_key(
    request: Request,
    session: Db,
    principal: PortalUser,
    name: Annotated[str, Form()],
    service: Annotated[str, Form()],
    model_ids: Annotated[list[int], Form()] = (),
    settings: Settings = Depends(get_settings_dep),
):
    body = ApiKeyCreate(name=name, service=service, model_ids=list(model_ids))
    key, secret = await keys.create_key(
        session, settings, request.app.state.runtimes, principal, body, client_ip(request)
    )
    return await _keys_table(request, session, principal, new_key=secret, new_key_name=key.name)


@router.get("/keys/{key_id}/reveal")
async def reveal_key(
    key_id: uuid.UUID,
    request: Request,
    session: Db,
    principal: PortalUser,
    settings: Settings = Depends(get_settings_dep),
):
    secret = await keys.reveal_key(session, settings, principal, key_id, client_ip(request))
    return JSONResponse({"key": secret}, headers={"Cache-Control": "no-store"})


@router.delete("/keys/{key_id}")
async def revoke_key(key_id: uuid.UUID, request: Request, session: Db, principal: PortalUser):
    await keys.revoke_key(session, principal, key_id, client_ip(request))
    return await _keys_table(request, session, principal)


@router.delete("/keys/{key_id}/permanent")
async def delete_key(key_id: uuid.UUID, request: Request, session: Db, principal: PortalUser):
    await keys.delete_key(session, principal, key_id, client_ip(request))
    return await _keys_table(request, session, principal)


@router.get("/playground")
async def playground(request: Request, session: Db, principal: PortalUser):
    await request.app.state.model_sync.run()
    started = await models.started_models(session, request.app.state.runtimes, principal)
    by_task = {task: [m for m in started if m.task == task] for task in ("llm", "tts", "stt")}
    return render(request, "playground.html", principal=principal, by_task=by_task)


@router.get("/alerts")
async def alerts(request: Request, principal: PortalUser):
    return render(request, "partials/alerts.html", principal=principal)
