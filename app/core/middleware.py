import asyncio
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.logstore.context import RequestContext, request_context
from app.logstore.pipeline import get_pipeline
from app.logstore.schema import build_record
from app.logstore.sections import Kind, Level, Section, section_for_module

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


class _BodyTooLarge(Exception):
    pass


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length", b"0")
        if declared.isdigit() and int(declared) > self.max_bytes:
            return await self._reject(scope, receive, send)
        received, started = 0, False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if started:
                raise
            await self._reject(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = {"error": {"code": "payload_too_large", "message": "request body too large"}}
        await JSONResponse(body, status_code=413)(scope, receive, send)


class HardeningMiddleware:
    def __init__(self, app: ASGIApp, hsts: bool):
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request_id = uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        async def hardened_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "same-origin"
                headers["Content-Security-Policy"] = CSP
                headers.setdefault(
                    "Cache-Control", "no-cache" if scope["path"].startswith("/portal/static/") else "no-store"
                )
                if self.hsts:
                    headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
            await send(message)

        token = request_context.set(RequestContext(request_id, "api"))
        try:
            await self.app(scope, receive, hardened_send)
        finally:
            request_context.reset(token)


def section_for_scope(scope: Scope) -> Section:
    """The section owning the matched endpoint; unmatched requests fall back to the path."""
    section = section_for_module(getattr(scope.get("endpoint"), "__module__", None) or "")
    return Section.PORTAL if section is Section.CORE and scope["path"].startswith("/portal") else section


class AccessLogMiddleware:
    """Writes one ``access`` entry per request once the response has completed."""

    def __init__(self, app: ASGIApp, exclude: tuple[str, ...]):
        self.app = app
        self.exclude = exclude

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = time.perf_counter()
        status = 500

        async def tracking_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except asyncio.CancelledError:
            status = 499
            raise
        except Exception:
            status = 500
            raise
        finally:
            if status >= 400 or not (self.exclude and scope["path"].startswith(self.exclude)):
                self._log(scope, status, round((time.perf_counter() - started) * 1000, 2))

    @staticmethod
    def _log(scope: Scope, status: int, duration_ms: float) -> None:
        principal = scope.get("state", {}).get("principal")
        client = scope.get("client")
        level = Level.ERROR if status >= 500 else Level.WARNING if status >= 400 else Level.INFO
        method, path = scope["method"], scope["path"]
        key_id = getattr(principal, "api_key_id", None)
        get_pipeline().submit(
            build_record(
                section_for_scope(scope),
                Kind.ACCESS,
                level,
                f"{method} {path} {status} {duration_ms:g}ms",
                method=method,
                path=path,
                query=scope.get("query_string", b"").decode("latin-1") or None,
                status=status,
                duration_ms=duration_ms,
                ip=client[0] if client else None,
                actor_id=str(principal.user_id) if principal else None,
                auth_type=principal.auth_type if principal else None,
                api_key_id=str(key_id) if key_id else None,
                user_agent=Headers(scope=scope).get("user-agent", "")[:300] or None,
            )
        )
