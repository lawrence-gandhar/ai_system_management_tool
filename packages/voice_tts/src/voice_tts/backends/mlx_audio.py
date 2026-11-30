from pathlib import Path

import numpy as np
from voice_plugin_sdk import ModelSpec


def _use_bundled_espeak() -> None:
    """Kokoro needs espeak for out-of-dictionary words; misaki only looks for a system install."""
    try:
        import espeakng_loader
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
    except ImportError:
        return
    EspeakWrapper.set_library(espeakng_loader.get_library_path())
    EspeakWrapper.set_data_path(espeakng_loader.get_data_path())


class MlxAudioBackend:
    def load(self, spec: ModelSpec) -> None:
        from mlx_audio.tts.utils import load_model

        _use_bundled_espeak()
        self._model = load_model(Path(spec.local_path))
        self._lang = spec.config.get("lang_code", "a")
        self._voices_dir = Path(spec.local_path) / "voices"

    def synthesize(self, text: str, voice: str | None, speed: float) -> tuple[np.ndarray, int]:
        results = list(self._model.generate(text=text, voice=voice, speed=speed, lang_code=self._lang))
        if not results:
            raise ValueError("model produced no audio")
        return np.concatenate([np.asarray(r.audio) for r in results]), results[0].sample_rate

    def voices(self) -> list[str]:
        return sorted(p.stem for p in self._voices_dir.glob("*")) if self._voices_dir.is_dir() else []

    def close(self) -> None:
        self._model = None
