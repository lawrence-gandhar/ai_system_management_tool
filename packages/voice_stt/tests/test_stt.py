import io
import wave

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers
from voice_plugin_sdk import ApiError, ModelSpec
from voice_stt.api import CHUNK, _save_upload
from voice_stt.audio import probe_duration
from voice_stt.engine import STTEngine
from voice_stt.settings import STTSettings


def wav(seconds: float) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x00\x00" * int(8000 * seconds))
    return buffer.getvalue()


class StubBackend:
    def load(self, spec): ...

    def close(self): ...

    def transcribe(self, path, language, task):
        return {
            "text": "  hi there ",
            "language": language,
            "segments": [{"start": 0, "end": 1.5, "text": " hi there "}],
        }


def spec(provider="huggingface", backend="mlx_whisper", ref="org/whisper") -> ModelSpec:
    return ModelSpec(id=1, name="w", task="stt", provider=provider, backend=backend, source_ref=ref)


async def test_probe_duration_real_ffprobe(tmp_path):
    good = tmp_path / "a.wav"
    good.write_bytes(wav(1.5))
    assert await probe_duration(str(good), "ffprobe") == pytest.approx(1.5, abs=0.05)
    bad = tmp_path / "b.wav"
    bad.write_bytes(b"not audio")
    with pytest.raises(ValueError):
        await probe_duration(str(bad), "ffprobe")
    with pytest.raises(ValueError):
        await probe_duration(str(good), "definitely-not-ffprobe")


async def test_engine_normalizes_results(tmp_path):
    engine = STTEngine(STTSettings(models_dir=tmp_path))
    engine._backends = {"mlx_whisper": StubBackend}
    result = await engine.transcribe(spec(), "x.wav", "en", "transcribe")
    assert result == {
        "text": "hi there",
        "language": "en",
        "segments": [{"start": 0.0, "end": 1.5, "text": "hi there"}],
    }


def test_whisper_paths_use_official_filenames(tmp_path):
    engine = STTEngine(STTSettings(models_dir=tmp_path))
    assert engine.path_for(spec("openai_whisper", "openai_whisper", "large-v3-turbo")).endswith(
        "whisper/large-v3-turbo.pt"
    )
    assert engine.path_for(spec()) == str(tmp_path / "stt" / "org" / "whisper")
    with pytest.raises(ValueError):
        engine.path_for(spec("openai_whisper", "openai_whisper", "not-a-model"))


def upload(name: str, content: bytes, content_type: str) -> UploadFile:
    return UploadFile(io.BytesIO(content), filename=name, headers=Headers({"content-type": content_type}))


async def test_save_upload_enforces_type_size_and_ignores_client_filename(tmp_path):
    path = await _save_upload(upload("../../evil.wav", b"abc", "audio/wav"), str(tmp_path), 10)
    assert path == str(tmp_path / "audio.wav")
    for file, status in [
        (upload("a.exe", b"abc", "application/octet-stream"), 415),
        (upload("a.wav", b"abc", "text/html"), 415),
        (upload("a.wav", b"", "audio/wav"), 422),
        (upload("a.wav", b"x" * 11, "audio/wav"), 413),
    ]:
        with pytest.raises(ApiError) as excinfo:
            await _save_upload(file, str(tmp_path), 10)
        assert excinfo.value.status_code == status


async def test_save_upload_streams_in_chunks(tmp_path):
    big = upload("a.wav", b"x" * (CHUNK + 5), "audio/wav")
    with pytest.raises(ApiError) as excinfo:
        await _save_upload(big, str(tmp_path), CHUNK)
    assert excinfo.value.status_code == 413
