from voice_plugin_sdk import LocalRuntime, ModelSpec

from voice_tts.backends.hf_transformers import HFTTSBackend
from voice_tts.backends.mlx_audio import MlxAudioBackend
from voice_tts.settings import TTSSettings
from voice_tts.wav import encode_wav


class TTSEngine(LocalRuntime):
    task = "tts"

    def __init__(self, settings: TTSSettings):
        super().__init__(settings, {"mlx_audio": MlxAudioBackend, "hf_transformers": HFTTSBackend})

    async def synthesize(self, spec: ModelSpec, text: str, voice: str | None, speed: float) -> bytes:
        def call(backend):
            samples, rate = backend.synthesize(text, voice, speed)
            return encode_wav(samples, rate)

        return await self.run(spec, call)

    async def voices(self, spec: ModelSpec) -> list[str]:
        return await self.run(spec, lambda backend: backend.voices())
