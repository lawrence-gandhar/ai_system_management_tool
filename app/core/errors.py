import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from voice_plugin_sdk import ApiError, BackendUnavailableError

from app.core.middleware import section_for_scope

log = logging.getLogger(__name__)

__all__ = ["ApiError", "register_error_handlers"]


def _body(code: str, message: str, request: Request, **extra) -> dict:
    return {
        "error": {"code": code, "message": message, "request_id": getattr(request.state, "request_id", None), **extra}
    }


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        code = getattr(exc, "code", f"http_{exc.status_code}")
        return JSONResponse(_body(code, str(exc.detail), request), exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse(_body("validation_error", "request validation failed", request, details=details), 422)

    @app.exception_handler(BackendUnavailableError)
    async def backend_unavailable(request: Request, exc: BackendUnavailableError):
        return JSONResponse(_body("backend_unavailable", str(exc), request), 400)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception(
            "unhandled error",
            extra={
                "request_id": getattr(request.state, "request_id", None),
                "section": section_for_scope(request.scope),
                "source": "api",
            },
        )
        return JSONResponse(_body("internal_error", "internal server error", request), 500)
