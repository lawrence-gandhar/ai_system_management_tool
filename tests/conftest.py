import io
import wave

import httpx
import numpy as np
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import Settings
from app.db.base import Base
from app.db.models import AIModel, ModelStatus, ServiceGrant
from app.db.session import Database
from app.main import create_app
from app.modules.users.service import create_user
from app.runtime.registry import to_spec

PASSWORD = "Passw0rd-long!"


class FakeOllamaCLI:
    def __init__(self):
        self.pulled, self.removed, self.installed_names, self.running_names = [], [], [], []

    async def installed(self):
        return [{"name": n} for n in self.installed_names]

    async def running(self):
        return [{"name": n} for n in self.running_names]

    async def pull(self, ref, on_progress):
        on_progress(50.0)
        self.pulled.append(ref)
        self.installed_names.append(ref if ":" in ref else f"{ref}:latest")

    async def start(self, ref):
        self.running_names.append(ref)

    async def stop(self, ref):
        self.running_names.remove(ref)

    async def remove(self, ref):
        self.removed.append(ref)


class FakeOllamaClient:
    """Models with "embed" in their name behave as embedding models."""

    def __init__(self, cli: FakeOllamaCLI):
        self._cli = cli

    async def capabilities(self, model):
        return ["embedding"] if "embed" in model else ["completion"]

    async def embed(self, payload):
        ref = payload["model"]
        if ref not in self._cli.running_names:
            self._cli.running_names.append(ref)
        return {"embeddings": [[0.5, -1.0]], "prompt_eval_count": 2}


class FakeTTSBackend:
    def load(self, spec): ...

    def close(self): ...

    def synthesize(self, text, voice, speed):
        return np.zeros(2400, dtype=np.float32), 24000

    def voices(self):
        return ["af_test"]


class FakeSTTBackend:
    def load(self, spec): ...

    def close(self): ...

    def transcribe(self, path, language, task):
        return {
            "text": " hello world ",
            "language": language or "en",
            "segments": [{"start": 0, "end": 1, "text": " hello world "}],
        }


def wav_bytes(seconds: float = 1.0) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x00\x00" * int(8000 * seconds))
    return buffer.getvalue()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        db_host="localhost",
        db_user="test",
        db_passwd="test",
        database="test",
        jwt_secret="j" * 40,
        api_key_pepper="p" * 40,
        cookie_secure=False,
        runtime_monitor_enabled=False,
        activity_refresh_enabled=False,
        log_dir=tmp_path / "logs",
        login_max_attempts=3,
        default_rate_limit_rpm=1000,
        max_request_mb=5,
    )


@pytest_asyncio.fixture
async def app(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("MODELS_DIR", str(tmp_path / "models"))
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}", connect_args={"timeout": 30})
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    application = create_app(settings, database=db)
    loaded = application.state.plugins.loaded
    ollama_cli = FakeOllamaCLI()
    for service in ("llm", "embed"):
        runtime = loaded[service].instance.runtime
        runtime._cli = ollama_cli
        fake = FakeOllamaClient(ollama_cli)
        monkeypatch.setattr(runtime._client, "capabilities", fake.capabilities)
        monkeypatch.setattr(runtime._client, "embed", fake.embed)
    loaded["tts"].instance.runtime._backends = {"mlx_audio": FakeTTSBackend, "hf_transformers": FakeTTSBackend}
    loaded["stt"].instance.runtime._backends = {"mlx_whisper": FakeSTTBackend, "openai_whisper": FakeSTTBackend}
    async with application.router.lifespan_context(application):
        yield application


@pytest_asyncio.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def make_user(app, email: str, role: str = "staff", *, must_change: bool = False, grants=("llm", "tts", "stt")):
    async with app.state.db.session() as session:
        user = await create_user(
            session, None, email=email, full_name=email.split("@")[0], role=role, password=PASSWORD
        )
        user.must_change_password = must_change
        session.add_all(ServiceGrant(user_id=user.id, service=s, all_models=True) for s in grants)
        await session.commit()
        return user


async def login(client, email: str, password: str = PASSWORD) -> dict[str, str]:
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    client.cookies.clear()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def install_ollama_model(app, name: str) -> None:
    app.state.plugins.loaded["llm"].instance.runtime._cli.installed_names.append(name)


async def add_model(
    app, name: str, task: str, *, default: bool = True, status=ModelStatus.DOWNLOADED, started: bool = True, **fields
):
    defaults = {
        "llm": ("ollama", "ollama", name),
        "tts": ("huggingface", "mlx_audio", "org/tts-model"),
        "stt": ("huggingface", "mlx_whisper", "org/stt-model"),
    }[task]
    provider, backend, ref = defaults
    if task == "llm":
        install_ollama_model(app, name)
    async with app.state.db.session() as session:
        model = AIModel(
            name=name,
            task=task,
            provider=provider,
            backend=backend,
            source_ref=ref,
            status=status,
            is_default=default,
            local_path=f"/models/{name}",
            **fields,
        )
        session.add(model)
        await session.commit()
        model_id = model.id
    if started and status == ModelStatus.DOWNLOADED:
        await app.state.plugins.loaded[task].instance.runtime.load(to_spec(model))
    return model_id


STARTED_DEFAULTS = {"llm": "qwen3:4b", "tts": "voice", "stt": "ear"}


async def start_model(app, task: str, name: str | None = None) -> int:
    name = name or STARTED_DEFAULTS[task]
    async with app.state.db.session() as session:
        model = await session.scalar(select(AIModel).where(AIModel.name == name))
    if model is None:
        await add_model(app, name, task, default=False, started=False)
        async with app.state.db.session() as session:
            model = await session.scalar(select(AIModel).where(AIModel.name == name))
    await app.state.plugins.loaded[task].instance.runtime.load(to_spec(model))
    return model.id


async def create_api_key(client, headers, app, service: str = "llm", **body):
    model_id = await start_model(app, service)
    payload = {"name": "k", "service": service, "model_ids": [model_id], **body}
    return await client.post("/api/v1/me/api-keys", headers=headers, json=payload)


@pytest_asyncio.fixture
async def admin(app, client):
    await make_user(app, "admin@example.com", "admin")
    return await login(client, "admin@example.com")


@pytest_asyncio.fixture
async def staff(app, client):
    user = await make_user(app, "staff@example.com")
    headers = await login(client, "staff@example.com")
    return user, headers
