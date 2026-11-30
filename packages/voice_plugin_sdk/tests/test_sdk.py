import asyncio
import threading

import pytest
from voice_plugin_sdk import (
    BackendUnavailableError,
    LocalRuntime,
    ModelSpec,
    PluginSettings,
    hf_snapshot_download,
    safe_remove,
    validate_model,
)


def spec(**overrides) -> ModelSpec:
    fields = {
        "id": 1,
        "name": "m",
        "task": "tts",
        "provider": "huggingface",
        "backend": "mlx_audio",
        "source_ref": "org/model",
    }
    return ModelSpec(**{**fields, **overrides})


@pytest.mark.parametrize(
    ("task", "provider", "backend", "ref"),
    [
        ("llm", "ollama", "ollama", "qwen3:4b"),
        ("llm", "ollama", "ollama", "hf.co/user/repo:Q4"),
        ("tts", "huggingface", "mlx_audio", "mlx-community/Kokoro-82M-bf16"),
        ("stt", "huggingface", "mlx_whisper", "mlx-community/whisper-tiny"),
        ("stt", "openai_whisper", "openai_whisper", "large-v3-turbo"),
    ],
)
def test_valid_models(task, provider, backend, ref):
    validate_model(task, provider, backend, ref)


@pytest.mark.parametrize(
    ("task", "provider", "backend", "ref"),
    [
        ("llm", "ollama", "ollama", "-rf"),
        ("llm", "ollama", "ollama", "a b"),
        ("llm", "ollama", "ollama", "x;rm"),
        ("llm", "ollama", "ollama", ""),
        ("llm", "huggingface", "ollama", "org/m"),
        ("tts", "ollama", "ollama", "x"),
        ("tts", "huggingface", "mlx_whisper", "org/m"),
        ("tts", "huggingface", "mlx_audio", "../../etc/passwd"),
        ("tts", "huggingface", "mlx_audio", "no-slash"),
        ("tts", "huggingface", "mlx_audio", "a/../b"),
        ("stt", "openai_whisper", "openai_whisper", "../x"),
        ("nope", "ollama", "ollama", "x"),
    ],
)
def test_invalid_models_rejected(task, provider, backend, ref):
    with pytest.raises(ValueError):
        validate_model(task, provider, backend, ref)


def test_safe_remove_stays_inside_root(tmp_path):
    root = tmp_path / "models"
    (root / "tts" / "org").mkdir(parents=True)
    victim = root / "tts" / "org" / "model"
    victim.mkdir()
    (victim / "w.bin").write_text("x")
    safe_remove(victim, root)
    assert not victim.exists()
    outside = tmp_path / "outside"
    outside.mkdir()
    for bad in (outside, root, root / ".." / "outside"):
        with pytest.raises(ValueError):
            safe_remove(bad, root)
    assert outside.exists() and root.exists()


def test_safe_remove_rejects_symlink_escape(tmp_path):
    root, outside = tmp_path / "models", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside)
    with pytest.raises(ValueError):
        safe_remove(root / "link", root)
    assert outside.exists()


class FakeBackend:
    closed = False

    def load(self, spec):
        self.spec = spec

    def close(self):
        FakeBackend.closed = True

    def work(self):
        return "done"


class MissingDependencyBackend(FakeBackend):
    def load(self, spec):
        raise ImportError("no module", name="misaki")


class LateImportBackend(FakeBackend):
    def work(self):
        raise ImportError("no module", name="spacy")


def runtime(tmp_path, **backends) -> LocalRuntime:
    rt = LocalRuntime(PluginSettings(models_dir=tmp_path), backends or {"mlx_audio": FakeBackend})
    rt.task = "tts"
    return rt


async def test_runtime_load_unload_cycle(tmp_path):
    rt = runtime(tmp_path)
    model = spec()
    assert await rt.loaded_ids([model]) == set()
    await rt.load(model)
    assert await rt.loaded_ids([model]) == {1}
    assert await rt.run(model, lambda backend: backend.work()) == "done"
    await rt.unload(model)
    assert await rt.loaded_ids([model]) == set() and FakeBackend.closed


async def test_runtime_keeps_backend_calls_on_one_thread(tmp_path):
    threads = []

    class ThreadRecordingBackend(FakeBackend):
        def load(self, spec):
            threads.append(threading.get_ident())

        def close(self):
            threads.append(threading.get_ident())

    rt = runtime(tmp_path, mlx_audio=ThreadRecordingBackend)
    model = spec()
    await rt.load(model)
    await asyncio.gather(*(rt.run(model, lambda _: threads.append(threading.get_ident())) for _ in range(8)))
    await rt.unload(model)

    assert len(threads) == 10
    assert len(set(threads)) == 1


async def test_runtime_reports_missing_dependencies(tmp_path):
    with pytest.raises(BackendUnavailableError, match="misaki"):
        await runtime(tmp_path, mlx_audio=MissingDependencyBackend).load(spec())
    with pytest.raises(BackendUnavailableError, match="spacy"):
        await runtime(tmp_path, mlx_audio=LateImportBackend).run(spec(), lambda backend: backend.work())
    with pytest.raises(BackendUnavailableError, match="not available"):
        await runtime(tmp_path).load(spec(backend="unknown"))


async def test_runtime_paths_and_installed(tmp_path):
    rt = runtime(tmp_path)
    model = spec()
    path = rt.path_for(model)
    assert path == str(tmp_path / "tts" / "org" / "model")
    assert not await rt.installed(model)
    (tmp_path / "tts" / "org" / "model").mkdir(parents=True)
    assert await rt.installed(model)
    await rt.remove(model)
    assert not await rt.installed(model)


def test_hf_download_reports_monotonic_progress(monkeypatch, tmp_path):
    class Info:
        siblings = [type("S", (), {"size": 100})(), type("S", (), {"size": 100})()]

    monkeypatch.setattr(
        "voice_plugin_sdk.downloads.HfApi", lambda: type("A", (), {"model_info": lambda *a, **k: Info()})()
    )

    def fake_download(repo, local_dir, tqdm_class):
        outer = tqdm_class(total=2, unit="it", disable=True)
        outer.update(1)
        for _ in range(4):
            bar = tqdm_class(total=100, unit="B", disable=True)
            bar.update(50)

    monkeypatch.setattr("voice_plugin_sdk.downloads.snapshot_download", fake_download)
    seen: list[float] = []
    hf_snapshot_download("org/m", tmp_path, seen.append)
    assert seen == sorted(seen) and seen[-1] == 99.0 and len(seen) == 4
