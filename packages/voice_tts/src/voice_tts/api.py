import logging

from fastapi import APIRouter, Depends, Response
from voice_plugin_sdk import ApiError, BackendUnavailableError, ServiceContext

from voice_tts.engine import TTSEngine
from voice_tts.schemas import SpeechRequest
from voice_tts.settings import TTSSettings

log = logging.getLogger(__name__)


def build_router(engine: TTSEngine, settings: TTSSettings, context_dep) -> APIRouter:
    router = APIRouter(tags=["tts"])

    @router.post("", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
    async def synthesize(request: SpeechRequest, ctx: ServiceContext = Depends(context_dep)) -> Response:
        spec = await ctx.authorize(request.model)
        async with ctx.track(spec) as usage:
            usage.input_text = request.text
            if len(request.text) > settings.max_chars:
                raise ApiError(422, "text_too_long", f"text exceeds {settings.max_chars} characters")
            try:
                audio = await engine.synthesize(spec, request.text, request.voice, request.speed)
            except BackendUnavailableError as exc:
                raise ApiError(400, "backend_unavailable", str(exc)) from exc
            except Exception as exc:
                log.exception("tts synthesis failed")
                raise ApiError(500, "tts_failed", "speech synthesis failed") from exc
            usage.characters = len(request.text)
        return Response(audio, media_type="audio/wav")

    @router.get("/voices")
    async def voices(model: str | None = None, ctx: ServiceContext = Depends(context_dep)) -> dict:
        spec = await ctx.authorize(model)
        return {"model": spec.name, "voices": sorted({*spec.config.get("voices", []), *await engine.voices(spec)})}

    return router
