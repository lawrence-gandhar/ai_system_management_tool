from pathlib import Path
from typing import Any

from voice_plugin_sdk import ModelSpec


class OpenAIWhisperBackend:
    def load(self, spec: ModelSpec) -> None:
        import whisper

        self._model = whisper.load_model(spec.source_ref, download_root=str(Path(spec.local_path).parent))

    def transcribe(self, audio_path: str, language: str | None, task: str) -> dict[str, Any]:
        return self._model.transcribe(audio_path, language=language, task=task, fp16=False)

    def close(self) -> None:
        self._model = None
