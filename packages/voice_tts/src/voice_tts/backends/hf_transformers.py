import numpy as np
from voice_plugin_sdk import ModelSpec


class HFTTSBackend:
    def load(self, spec: ModelSpec) -> None:
        from transformers import pipeline

        self._pipe = pipeline("text-to-speech", model=spec.local_path)

    def synthesize(self, text: str, voice: str | None, speed: float) -> tuple[np.ndarray, int]:
        output = self._pipe(text)
        return np.asarray(output["audio"]), int(output["sampling_rate"])

    def voices(self) -> list[str]:
        return []

    def close(self) -> None:
        self._pipe = None
