import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import HTTPException, Request
from voice_plugin_sdk import ApiError, ModelSpec, Usage

from app.core.deps import Principal, client_ip
from app.db.models import RequestLog
from app.logstore.redact import redact_text
from app.modules.models import service as models
from app.modules.usage import service as usage_service
from app.runtime.registry import to_spec

log = logging.getLogger(__name__)
_pending: set[asyncio.Task] = set()
BACKGROUND_EXITS = (asyncio.CancelledError, GeneratorExit)
MODEL_MISSES = {"model_not_available", "no_default_model"}


def _classify(exc: BaseException) -> tuple[int, str]:
    if isinstance(exc, BACKGROUND_EXITS):
        return 499, "client_closed"
    if isinstance(exc, HTTPException):
        return exc.status_code, getattr(exc, "code", f"http_{exc.status_code}")
    return 500, "internal_error"


def _content(text: str | None) -> str | None:
    """Mask secrets and drop characters the database cannot store."""
    if not text:
        return None
    return redact_text(text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8"))


class HostServiceContext:
    def __init__(self, request: Request, principal: Principal, service: str):
        self._request = request
        self._principal = principal
        self._service = service
        self._started = time.perf_counter()
        self._db = request.app.state.db

    def _entry(self, model: ModelSpec | None, status: int, error: str | None, usage: Usage | None) -> RequestLog:
        request = self._request
        return RequestLog(
            request_id=getattr(request.state, "request_id", "-"),
            user_id=self._principal.user_id,
            api_key_id=self._principal.api_key_id,
            auth_type=self._principal.auth_type,
            service=self._service,
            endpoint=f"{request.method} {request.url.path}"[:200],
            model_id=model.id if model else None,
            model_name=model.name if model else None,
            status_code=status,
            error_code=error,
            latency_ms=int((time.perf_counter() - self._started) * 1000),
            client_ip=client_ip(request),
            user_agent=(request.headers.get("user-agent") or "")[:300] or None,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            characters=usage.characters if usage else 0,
            audio_seconds=usage.audio_seconds if usage else 0.0,
            input_text=_content(usage.input_text) if usage else None,
            output_text=_content("".join(usage.output)) if usage else None,
        )

    async def _write(self, model: ModelSpec | None, status: int, error: str | None, usage: Usage | None) -> None:
        try:
            async with self._db.session() as session:
                await usage_service.record_request(session, self._entry(model, status, error, usage), usage)
        except Exception:
            log.exception("failed to record usage")

    async def authorize(self, model_name: str | None = None) -> ModelSpec:
        principal, state = self._principal, self._request.app.state
        try:
            if principal.key_services is not None and self._service not in principal.key_services:
                raise ApiError(
                    403,
                    "service_not_in_key_scope",
                    f"This API key is not allowed to use the {self._service.upper()} service.",
                )
            limit = principal.rate_limit_rpm or state.settings.default_rate_limit_rpm
            if (wait := state.rate_limiter.hit(f"user:{principal.user_id}", limit)) is not None:
                raise ApiError(429, "rate_limited", "rate limit exceeded", headers={"Retry-After": str(int(wait))})
            if state.monitor.is_offline(self._service):
                raise ApiError(503, "runtime_offline", state.monitor.offline_message(self._service))
            async with self._db.session() as session:
                await models.ensure_service_access(session, principal, self._service)
                try:
                    model = await models.resolve_model(session, principal, self._service, model_name)
                except ApiError as exc:
                    if exc.code not in MODEL_MISSES:
                        raise
                    await state.model_sync.run()
                    model = await models.resolve_model(session, principal, self._service, model_name)
                await models.ensure_started(state.runtimes, model)
                await usage_service.enforce_quota(session, principal.user_id, self._service)
        except ApiError as exc:
            await self._write(None, exc.status_code, exc.code, None)
            raise
        return to_spec(model)

    @asynccontextmanager
    async def track(self, model: ModelSpec | None = None):
        usage, status, error, background = Usage(), 200, None, False
        try:
            yield usage
        except BaseException as exc:
            status, error = _classify(exc)
            background = isinstance(exc, BACKGROUND_EXITS)
            raise
        finally:
            write = self._write(model, status, error, usage)
            if background:
                task = asyncio.ensure_future(write)
                _pending.add(task)
                task.add_done_callback(_pending.discard)
            else:
                await write

    async def available_models(self) -> list[ModelSpec]:
        await self._request.app.state.model_sync.run()
        async with self._db.session() as session:
            return [to_spec(m) for m in await models.available_models(session, self._principal, self._service)]
