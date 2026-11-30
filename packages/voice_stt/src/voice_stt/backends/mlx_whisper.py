from typing import Any

from voice_plugin_sdk import ModelSpec


class MlxWhisperBackend:
    def load(self, spec: ModelSpec) -> None:
        import mlx.core as mx
        from mlx_whisper.transcribe import ModelHolder

        self._path = spec.local_path
        ModelHolder.get_model(self._path, mx.float16)

    def transcribe(self, audio_path: str, language: str | None, task: str) -> dict[str, Any]:
        import mlx_whisper

        return mlx_whisper.transcribe(audio_path, path_or_hf_repo=self._path, language=language, task=task)

    def close(self) -> None:
        from mlx_whisper.transcribe import ModelHolder

        ModelHolder.model = ModelHolder.model_path = None
