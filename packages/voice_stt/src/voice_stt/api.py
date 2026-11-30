import logging
import tempfile
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile
from voice_plugin_sdk import ApiError, BackendUnavailableError, ServiceContext

from voice_stt.audio import probe_duration
from voice_stt.engine import STTEngine
from voice_stt.schemas import TranscriptionResponse
from voice_stt.settings import STTSettings

log = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".webm", ".mp4", ".aac"}
ALLOWED_TYPES = ("audio/", "video/webm", "video/mp4", "application/ogg", "application/octet-stream")
CHUNK = 1024 * 1024


async def _save_upload(file: UploadFile, directory: str, max_bytes: int) -> str:
    extension = Path(file.filename or "").suffix.lower()
    if extension not in ALLOWED_EXTENSIONS or not (file.content_type or "").startswith(ALLOWED_TYPES):
        raise ApiError(415, "unsupported_media_type", "unsupported audio file type")
    path = Path(directory) / f"audio{extension}"
    size = 0
    with path.open("wb") as out:
        while chunk := await file.read(CHUNK):
            size += len(chunk)
            if size > max_bytes:
                raise ApiError(413, "file_too_large", "audio file exceeds the upload limit")
            out.write(chunk)
    if size == 0:
        raise ApiError(422, "empty_file", "audio file is empty")
    return str(path)


def build_router(engine: STTEngine, settings: STTSettings, context_dep) -> APIRouter:
    router = APIRouter(tags=["stt"])

    @router.post("", response_model=TranscriptionResponse)
    async def transcribe(
        file: Annotated[UploadFile, File()],
        ctx: ServiceContext = Depends(context_dep),
        model: Annotated[str | None, Form(max_length=200)] = None,
        language: Annotated[str | None, Form(pattern=r"^[a-z]{2,3}$")] = None,
        task: Annotated[Literal["transcribe", "translate"], Form()] = "transcribe",
    ) -> TranscriptionResponse:
        spec = await ctx.authorize(model)
        async with ctx.track(spec) as usage:
            usage.input_text = f"file: {file.filename}, task: {task}, language: {language or 'auto'}"
            with tempfile.TemporaryDirectory() as directory:
                path = await _save_upload(file, directory, settings.max_upload_mb * CHUNK)
                try:
                    duration = await probe_duration(path, settings.ffprobe_bin)
                except ValueError as exc:
                    raise ApiError(422, "invalid_audio", str(exc)) from exc
                if duration > settings.max_audio_seconds:
                    raise ApiError(422, "audio_too_long", f"audio exceeds {settings.max_audio_seconds} seconds")
                usage.audio_seconds = duration
                try:
                    result = await engine.transcribe(spec, path, language, task)
                except BackendUnavailableError as exc:
                    raise ApiError(400, "backend_unavailable", str(exc)) from exc
                except Exception as exc:
                    log.exception("stt transcription failed")
                    raise ApiError(500, "stt_failed", "transcription failed") from exc
                usage.output.append(result["text"])
        return TranscriptionResponse(model=spec.name, duration_s=round(duration, 3), **result)

    return router
