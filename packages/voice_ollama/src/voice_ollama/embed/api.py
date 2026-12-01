import base64
import logging
import struct

from fastapi import APIRouter, Depends
from voice_plugin_sdk import ApiError, ModelSpec, ServiceContext, Usage

from voice_ollama.core.client import OllamaError
from voice_ollama.embed.schemas import EmbeddingRequest
from voice_ollama.embed.service import EmbeddingService

log = logging.getLogger(__name__)


def _upstream_error(exc: OllamaError) -> ApiError:
    log.warning("ollama embedding request failed: %s", exc)
    if exc.status_code == 400:
        return ApiError(400, "embedding_rejected", "the model rejected this input or its options")
    return ApiError(502, "embedding_upstream_error", "embedding backend request failed")


def encode_base64(vector: list[float]) -> str:
    """Little-endian 32-bit floats, as OpenAI clients expect."""
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode()


async def _embed(
    ctx: ServiceContext, service: EmbeddingService, request: EmbeddingRequest
) -> tuple[ModelSpec, list[list[float]], Usage]:
    spec = await ctx.authorize(request.model)
    async with ctx.track(spec) as usage:
        try:
            return spec, await service.embed(spec, request, usage), usage
        except OllamaError as exc:
            raise _upstream_error(exc) from exc


def build_routers(service: EmbeddingService, context_dep) -> list[tuple[str, APIRouter]]:
    custom = APIRouter(tags=["embeddings"])
    openai = APIRouter(tags=["embeddings-openai"])

    @custom.post("")
    async def embed(request: EmbeddingRequest, ctx: ServiceContext = Depends(context_dep)):
        spec, vectors, usage = await _embed(ctx, service, request)
        return {"model": spec.name, "embeddings": vectors, "usage": {"prompt_tokens": usage.prompt_tokens}}

    @openai.post("/embeddings")
    async def embeddings(request: EmbeddingRequest, ctx: ServiceContext = Depends(context_dep)):
        spec, vectors, usage = await _embed(ctx, service, request)
        encode = encode_base64 if request.encoding_format == "base64" else list
        return {
            "object": "list",
            "model": spec.name,
            "data": [{"object": "embedding", "index": i, "embedding": encode(v)} for i, v in enumerate(vectors)],
            "usage": {"prompt_tokens": usage.prompt_tokens, "total_tokens": usage.prompt_tokens},
        }

    return [("/api/v1/embed", custom), ("/v1", openai)]
