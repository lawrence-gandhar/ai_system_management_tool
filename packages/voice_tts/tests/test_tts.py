import io

import numpy as np
import pytest
import soundfile as sf
from voice_plugin_sdk import BackendUnavailableError, ModelSpec
from voice_tts.engine import TTSEngine
from voice_tts.settings import TTSSettings
from voice_tts.wav import encode_wav


class StubBackend:
    def load(self, spec): ...

    def close(self): ...

    def synthesize(self, text, voice, speed):
        return np.linspace(-1, 1, 2400, dtype=np.float32).reshape(1, -1), 24000

    def voices(self):
        return ["b", "a"]


def spec() -> ModelSpec:
    return ModelSpec(id=1, name="v", task="tts", provider="huggingface", backend="mlx_audio", source_ref="org/voice")


def engine(tmp_path) -> TTSEngine:
    eng = TTSEngine(TTSSettings(models_dir=tmp_path))
    eng._backends = {"mlx_audio": StubBackend}
    return eng


def test_wav_encoding_is_valid_pcm16():
    data, rate = sf.read(io.BytesIO(encode_wav(np.zeros((1, 480), dtype=np.float32), 24000)))
    assert rate == 24000 and len(data) == 480


async def test_engine_synthesizes_wav(tmp_path):
    audio = await engine(tmp_path).synthesize(spec(), "hello", None, 1.0)
    data, rate = sf.read(io.BytesIO(audio))
    assert rate == 24000 and len(data) == 2400 and data.ndim == 1


async def test_engine_lists_voices_and_unloads(tmp_path):
    eng = engine(tmp_path)
    assert await eng.voices(spec()) == ["b", "a"]
    assert await eng.loaded_ids([spec()]) == {1}
    await eng.unload(spec())
    assert await eng.loaded_ids([spec()]) == set()


async def test_unknown_backend_is_unavailable(tmp_path):
    eng = TTSEngine(TTSSettings(models_dir=tmp_path))
    with pytest.raises(BackendUnavailableError):
        await eng.synthesize(spec().model_copy(update={"backend": "nope"}), "x", None, 1.0)


def test_model_path_is_namespaced_by_task(tmp_path):
    assert engine(tmp_path).path_for(spec()) == str(tmp_path / "tts" / "org" / "voice")
