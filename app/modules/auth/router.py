from fastapi import APIRouter, Depends, Request, Response

from app.core.deps import CurrentUserPending, Db, client_ip, get_settings_dep
from app.db.models import User
from app.modules.auth import service
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    MeResponse,
    TokenResponse,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _token_response(settings, token: str, must_change: bool) -> TokenResponse:
    return TokenResponse(
        access_token=token, expires_in=settings.jwt_expire_minutes * 60, must_change_password=must_change
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest, request: Request, response: Response, session: Db, settings=Depends(get_settings_dep)
):
    user, token = await service.authenticate(
        session, settings, request.app.state.login_limiter, body.email, body.password, client_ip(request)
    )
    service.set_session_cookies(response, settings, token)
    return _token_response(settings, token, user.must_change_password)


@router.post("/logout", status_code=204)
async def logout(response: Response) -> None:
    service.clear_session_cookies(response)


@router.get("/me", response_model=MeResponse)
async def me(principal: CurrentUserPending, session: Db):
    return await session.get(User, principal.user_id)


@router.post("/password", response_model=TokenResponse)
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    response: Response,
    principal: CurrentUserPending,
    session: Db,
    settings=Depends(get_settings_dep),
):
    token = await service.change_password(
        session, settings, principal.user_id, body.current_password, body.new_password, client_ip(request)
    )
    service.set_session_cookies(response, settings, token)
    return _token_response(settings, token, False)
