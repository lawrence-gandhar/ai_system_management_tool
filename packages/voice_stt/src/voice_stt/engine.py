from pathlib import Path
from typing import Any

import anyio.to_thread
from voice_plugin_sdk import LocalRuntime, ModelSpec, ProgressCallback, safe_remove

from voice_stt.backends.hf_transformers import HFWhisperBackend
from voice_stt.backends.mlx_whisper import MlxWhisperBackend
from voice_stt.backends.openai_whisper import OpenAIWhisperBackend
from voice_stt.settings import STTSettings


class STTEngine(LocalRuntime):
    task = "stt"

    def __init__(self, settings: STTSettings):
        super().__init__(
            settings,
            {
                "mlx_whisper": MlxWhisperBackend,
                "openai_whisper": OpenAIWhisperBackend,
                "hf_transformers": HFWhisperBackend,
            },
        )

    def path_for(self, spec: ModelSpec) -> str | None:
        if spec.provider != "openai_whisper":
            return super().path_for(spec)
        import whisper

        if spec.source_ref not in whisper._MODELS:
            raise ValueError(f"unknown whisper model '{spec.source_ref}'")
        return str(self.settings.models_dir / "whisper" / Path(whisper._MODELS[spec.source_ref]).name)

    async def download(self, spec: ModelSpec, on_progress: ProgressCallback) -> None:
        if spec.provider != "openai_whisper":
            return await super().download(spec, on_progress)
        import whisper

        root = Path(self.path_for(spec)).parent
        await anyio.to_thread.run_sync(
            lambda: whisper.load_model(spec.source_ref, device="cpu", download_root=str(root))
        )

    async def remove(self, spec: ModelSpec) -> None:
        await self.unload(spec)
        await anyio.to_thread.run_sync(safe_remove, Path(self.path_for(spec)), self.settings.models_dir)

    async def transcribe(self, spec: ModelSpec, audio_path: str, language: str | None, task: str) -> dict[str, Any]:
        result = await self.run(spec, lambda backend: backend.transcribe(audio_path, language, task))
        return {
            "text": result["text"].strip(),
            "language": result.get("language"),
            "segments": [
                {"start": float(s["start"]), "end": float(s["end"]), "text": s["text"].strip()}
                for s in result.get("segments", [])
            ],
        }
