import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from voice_plugin_sdk import ApiError, ModelSpec, ServiceContext, Usage

from voice_ollama.core.client import OllamaError
from voice_ollama.llm.schemas import ChatRequest, GenerateRequest
from voice_ollama.llm.service import ChatResult, LLMService

log = logging.getLogger(__name__)

Encoder = Callable[[str, str | None, Usage], dict[str, Any] | None]


def _upstream_error(exc: OllamaError) -> ApiError:
    log.warning("ollama request failed: %s", exc)
    if exc.status_code == 504:
        return ApiError(504, "llm_upstream_timeout", "LLM backend timed out")
    return ApiError(502, "llm_upstream_error", "LLM backend request failed")


def _sse(payload: dict[str, Any] | str) -> str:
    return f"data: {payload if isinstance(payload, str) else json.dumps(payload)}\n\n"


async def _events(
    ctx: ServiceContext, service: LLMService, spec: ModelSpec, request: ChatRequest, encode: Encoder, end: str | None
) -> AsyncIterator[str]:
    try:
        async with ctx.track(spec) as usage:
            try:
                async for delta, finish in service.stream(spec, request, usage):
                    if (chunk := encode(delta, finish, usage)) is not None:
                        yield _sse(chunk)
            except OllamaError as exc:
                raise _upstream_error(exc) from exc
    except ApiError as exc:
        yield _sse({"error": {"code": exc.code, "message": exc.detail}})
    if end:
        yield _sse(end)


async def _chat(
    ctx: ServiceContext, service: LLMService, spec: ModelSpec, request: ChatRequest
) -> tuple[ChatResult, Usage]:
    async with ctx.track(spec) as usage:
        try:
            return await service.chat(spec, request, usage), usage
        except OllamaError as exc:
            raise _upstream_error(exc) from exc


def _usage_dict(usage: Usage) -> dict[str, int]:
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.prompt_tokens + usage.completion_tokens,
    }


def _custom_chunk(delta: str, finish: str | None, usage: Usage) -> dict[str, Any]:
    if finish is None:
        return {"delta": delta} if delta else {"thinking": True}
    return {"done": True, "finish_reason": finish, "usage": _usage_dict(usage)}


def build_routers(service: LLMService, context_dep) -> list[tuple[str, APIRouter]]:
    custom = APIRouter(tags=["llm"])
    openai = APIRouter(tags=["llm-openai"])
    sse = {"media_type": "text/event-stream", "headers": {"Cache-Control": "no-cache"}}

    @custom.post("/chat")
    async def chat(request: ChatRequest, ctx: ServiceContext = Depends(context_dep)):
        spec = await ctx.authorize(request.model)
        if request.stream:
            return StreamingResponse(_events(ctx, service, spec, request, _custom_chunk, None), **sse)
        result, usage = await _chat(ctx, service, spec, request)
        return {
            "model": spec.name,
            "message": {"role": "assistant", "content": result.text},
            "finish_reason": result.finish_reason,
            "usage": _usage_dict(usage),
        }

    @custom.post("/generate")
    async def generate(request: GenerateRequest, ctx: ServiceContext = Depends(context_dep)):
        spec = await ctx.authorize(request.model)
        chat_request = request.as_chat()
        if request.stream:
            return StreamingResponse(_events(ctx, service, spec, chat_request, _custom_chunk, None), **sse)
        result, usage = await _chat(ctx, service, spec, chat_request)
        return {
            "model": spec.name,
            "response": result.text,
            "finish_reason": result.finish_reason,
            "usage": _usage_dict(usage),
        }

    @openai.post("/chat/completions")
    async def completions(request: ChatRequest, ctx: ServiceContext = Depends(context_dep)):
        spec = await ctx.authorize(request.model)
        completion_id, created = f"chatcmpl-{uuid.uuid4().hex}", int(time.time())

        def envelope(object_: str, choice: dict[str, Any], **extra: Any) -> dict[str, Any]:
            return {
                "id": completion_id,
                "object": object_,
                "created": created,
                "model": spec.name,
                "choices": [{"index": 0, **choice}],
                **extra,
            }

        if request.stream:

            def encode(delta: str, finish: str | None, usage: Usage) -> dict[str, Any] | None:
                if finish is None and not delta:
                    return None
                return envelope(
                    "chat.completion.chunk",
                    {"delta": {"content": delta} if finish is None else {}, "finish_reason": finish},
                )

            return StreamingResponse(_events(ctx, service, spec, request, encode, "[DONE]"), **sse)
        result, usage = await _chat(ctx, service, spec, request)
        return envelope(
            "chat.completion",
            {"message": {"role": "assistant", "content": result.text}, "finish_reason": result.finish_reason},
            usage=_usage_dict(usage),
        )

    @openai.get("/models")
    async def models(ctx: ServiceContext = Depends(context_dep)):
        return {
            "object": "list",
            "data": [
                {"id": m.name, "object": "model", "created": m.created, "owned_by": "local"}
                for m in await ctx.available_models()
            ],
        }

    return [("/api/v1/llm", custom), ("/v1", openai)]
