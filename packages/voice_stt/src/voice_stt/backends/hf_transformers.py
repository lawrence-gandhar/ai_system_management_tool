from typing import Any

from voice_plugin_sdk import ModelSpec


class HFWhisperBackend:
    def load(self, spec: ModelSpec) -> None:
        from transformers import pipeline

        self._pipe = pipeline(
            "automatic-speech-recognition", model=spec.local_path, chunk_length_s=30, return_timestamps=True
        )

    def transcribe(self, audio_path: str, language: str | None, task: str) -> dict[str, Any]:
        kwargs = {"task": task, **({"language": language} if language else {})}
        output = self._pipe(audio_path, generate_kwargs=kwargs)
        segments = [
            {"start": c["timestamp"][0] or 0.0, "end": c["timestamp"][1] or 0.0, "text": c["text"]}
            for c in output.get("chunks", [])
        ]
        return {"text": output["text"], "language": language, "segments": segments}

    def close(self) -> None:
        self._pipe = None
