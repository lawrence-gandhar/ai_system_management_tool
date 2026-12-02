import asyncio

from tests.conftest import add_model, install_ollama_model, make_user


async def _register(client, admin, **overrides):
    body = {
        "name": "phi4-mini",
        "task": "llm",
        "provider": "ollama",
        "backend": "ollama",
        "source_ref": "phi4-mini",
        **overrides,
    }
    return await client.post("/api/v1/admin/models", headers=admin, json=body)


async def _wait_for_model(client, admin, model_id):
    for _ in range(100):
        model = (await client.get(f"/api/v1/admin/models/{model_id}", headers=admin)).json()
        if model["status"] != "downloading":
            return model
        await asyncio.sleep(0.05)
    raise AssertionError("download did not finish")


async def test_register_detects_installed_ollama_model(app, client, admin):
    install_ollama_model(app, "qwen3:4b")
    installed = await _register(client, admin, name="qwen3:4b", source_ref="qwen3:4b")
    assert installed.status_code == 201 and installed.json()["status"] == "downloaded"
    missing = await _register(client, admin)
    assert missing.json()["status"] == "registered"
    assert (await _register(client, admin)).status_code == 409


async def test_registration_validation(client, admin):
    cases = [
        {"source_ref": "-rf"},
        {"source_ref": "a b"},
        {"provider": "huggingface", "backend": "ollama"},
        {"task": "tts", "provider": "ollama", "backend": "ollama"},
        {"task": "tts", "provider": "huggingface", "backend": "mlx_audio", "source_ref": "../../etc/passwd"},
        {"name": "../evil"},
    ]
    for case in cases:
        assert (await _register(client, admin, **case)).status_code == 422, case


async def test_download_job_lifecycle_for_ollama(app, client, admin):
    model = (await _register(client, admin)).json()
    job = await client.post(f"/api/v1/admin/models/{model['id']}/download", headers=admin)
    assert job.status_code == 202
    assert (await _wait_for_model(client, admin, model["id"]))["status"] == "downloaded"
    state = (await client.get(f"/api/v1/admin/jobs/{job.json()['id']}", headers=admin)).json()
    assert state["status"] == "succeeded" and state["progress_pct"] == 100


async def test_failed_download_records_error(app, client, admin):
    model = (await _register(client, admin)).json()

    async def boom(ref, on_progress):
        raise RuntimeError("registry unreachable")

    app.state.plugins.loaded["llm"].instance.runtime._cli.pull = boom
    job = (await client.post(f"/api/v1/admin/models/{model['id']}/download", headers=admin)).json()
    assert (await _wait_for_model(client, admin, model["id"]))["status"] == "failed"
    state = (await client.get(f"/api/v1/admin/jobs/{job['id']}", headers=admin)).json()
    assert state["status"] == "failed" and "registry unreachable" in state["message"]


async def test_load_requires_download_and_toggles_loaded_flag(app, client, admin):
    install_ollama_model(app, "qwen3:4b")
    model = (await _register(client, admin, name="qwen3:4b", source_ref="qwen3:4b")).json()
    pending = (await _register(client, admin)).json()
    assert (await client.post(f"/api/v1/admin/models/{pending['id']}/load", headers=admin)).status_code == 409
    assert (await client.post(f"/api/v1/admin/models/{model['id']}/load", headers=admin)).status_code == 204
    assert (await client.get(f"/api/v1/admin/models/{model['id']}", headers=admin)).json()["loaded"] is True
    assert (await client.post(f"/api/v1/admin/models/{model['id']}/unload", headers=admin)).status_code == 204
    assert (await client.get(f"/api/v1/admin/models/{model['id']}", headers=admin)).json()["loaded"] is False


async def test_local_model_load_unload(app, client, admin):
    model_id = await add_model(app, "voice", "tts", default=False)
    assert (await client.post(f"/api/v1/admin/models/{model_id}/load", headers=admin)).status_code == 204
    assert (await client.get(f"/api/v1/admin/models/{model_id}", headers=admin)).json()["loaded"] is True
    assert (await client.post(f"/api/v1/admin/models/{model_id}/unload", headers=admin)).status_code == 204
    assert (await client.get(f"/api/v1/admin/models/{model_id}", headers=admin)).json()["loaded"] is False


async def test_single_default_per_task(app, client, admin):
    first = await add_model(app, "a", "llm", default=True)
    second = await add_model(app, "b", "llm", default=False)
    assert (await client.post(f"/api/v1/admin/models/{second}/default", headers=admin)).status_code == 200
    models = {m["name"]: m["is_default"] for m in (await client.get("/api/v1/admin/models", headers=admin)).json()}
    assert models == {"a": False, "b": True} and first


async def test_delete_with_purge_removes_from_host(app, client, admin):
    install_ollama_model(app, "qwen3:4b")
    model = (await _register(client, admin, name="qwen3:4b", source_ref="qwen3:4b")).json()
    assert (
        await client.delete(f"/api/v1/admin/models/{model['id']}", headers=admin, params={"purge": True})
    ).status_code == 204
    assert app.state.plugins.loaded["llm"].instance.runtime._cli.removed == ["qwen3:4b"]
    assert (await client.get(f"/api/v1/admin/models/{model['id']}", headers=admin)).status_code == 404


async def test_staff_only_sees_granted_downloaded_models(app, client):
    user = await make_user(app, "s@example.com", grants=())
    a, b = await add_model(app, "a", "llm"), await add_model(app, "b", "llm", default=False)
    await add_model(app, "pending", "llm", default=False, status="registered")
    from app.db.models import ModelGrant, ServiceGrant

    async with app.state.db.session() as session:
        session.add_all(
            [ServiceGrant(user_id=user.id, service="llm", all_models=False), ModelGrant(user_id=user.id, model_id=b)]
        )
        await session.commit()
    login = await client.post("/api/v1/auth/login", json={"email": "s@example.com", "password": "Passw0rd-long!"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    visible = (await client.get("/api/v1/me/models", headers=headers)).json()
    assert [m["name"] for m in visible] == ["b"] and a
    assert "source_ref" not in visible[0]


import json  # noqa: E402

import pytest  # noqa: E402
import respx  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from voice_plugin_sdk import resolve_reference  # noqa: E402

from app.modules.models.catalog import load_catalog  # noqa: E402
from app.modules.models.schemas import ModelCreate  # noqa: E402


@pytest.mark.parametrize(
    ("provider", "ref", "url", "expected"),
    [
        ("huggingface", None, "https://huggingface.co/org/repo", ("org/repo", "https://huggingface.co/org/repo")),
        (
            "huggingface",
            None,
            "https://huggingface.co/org/repo/tree/main",
            ("org/repo", "https://huggingface.co/org/repo/tree/main"),
        ),
        ("ollama", None, "https://ollama.com/library/m:1b", ("m:1b", "https://ollama.com/library/m:1b")),
        ("ollama", None, "https://ollama.com/someone/m:1b", ("someone/m:1b", "https://ollama.com/someone/m:1b")),
        ("ollama", "m", "https://ollama.com/library/m", ("m", "https://ollama.com/library/m")),
        ("ollama", "m:1b", None, ("m:1b", "https://ollama.com/library/m:1b")),
        ("huggingface", "org/repo", None, ("org/repo", "https://huggingface.co/org/repo")),
        ("openai_whisper", "base", None, ("base", None)),
        ("openai_whisper", "base", "https://github.com/openai/whisper", ("base", "https://github.com/openai/whisper")),
    ],
)
def test_resolve_reference(provider, ref, url, expected):
    assert resolve_reference(provider, ref, url) == expected


@pytest.mark.parametrize(
    ("provider", "ref", "url"),
    [
        ("huggingface", None, "http://huggingface.co/org/repo"),
        ("huggingface", None, "https://huggingface.co/org"),
        ("huggingface", None, "https://ollama.com/library/m"),
        ("huggingface", "other/repo", "https://huggingface.co/org/repo"),
        ("ollama", None, "https://ollama.com/library"),
        ("ollama", None, None),
    ],
)
def test_resolve_reference_rejects(provider, ref, url):
    with pytest.raises(ValueError):
        resolve_reference(provider, ref, url)


def test_model_create_derives_reference_from_url():
    body = ModelCreate(
        name="m", task="tts", provider="huggingface", backend="mlx_audio", repository_url="https://huggingface.co/a/b"
    )
    assert body.source_ref == "a/b"
    with pytest.raises(ValidationError):
        ModelCreate(name="m", task="tts", provider="huggingface", backend="mlx_audio")


def test_shipped_catalog_is_valid_and_has_repository_urls(settings):
    entries = load_catalog(settings.model_catalog_file)
    assert entries and all(e.source_ref and e.repository_url for e in entries)


def test_catalog_comes_from_file_not_code(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "name": "x",
                        "task": "stt",
                        "provider": "huggingface",
                        "backend": "mlx_whisper",
                        "repository_url": "https://huggingface.co/a/b",
                    }
                ]
            }
        )
    )
    assert [(e.name, e.source_ref) for e in load_catalog(path)] == [("x", "a/b")]
    path.write_text(
        json.dumps(
            {
                "models": [
                    {"name": "x", "task": "stt", "provider": "huggingface", "backend": "nope", "source_ref": "a/b"}
                ]
            }
        )
    )
    with pytest.raises(ValidationError):
        load_catalog(path)
    assert load_catalog(tmp_path / "missing.json") == []


async def test_catalog_endpoint_lists_only_installed_tasks(client, admin):
    body = (await client.get("/api/v1/admin/models/catalog", headers=admin)).json()
    assert set(body) == {"llm", "tts", "stt", "embed"} and body["llm"]
    assert all(e["repository_url"].startswith("https://ollama.com/") for e in body["llm"])
    assert body["tts"][0]["repository_url"].startswith("https://huggingface.co/")


async def test_inspect_reports_exact_remote_size(client, admin):
    manifest = {"config": {"size": 10}, "layers": [{"size": 1000}, {"size": 234}]}
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://registry.ollama.ai/v2/library/m/manifests/1b").respond(json=manifest)
        mock.get("https://registry.ollama.ai/v2/library/missing/manifests/latest").respond(404)
        found = await client.get(
            "/api/v1/admin/models/inspect",
            headers=admin,
            params={"task": "llm", "provider": "ollama", "repository_url": "https://ollama.com/library/m:1b"},
        )
        missing = await client.get(
            "/api/v1/admin/models/inspect",
            headers=admin,
            params={"task": "llm", "provider": "ollama", "source_ref": "missing"},
        )
    assert found.status_code == 200
    assert found.json() | {"installed": None} == {
        "task": "llm",
        "provider": "ollama",
        "source_ref": "m:1b",
        "repository_url": "https://ollama.com/library/m:1b",
        "size_bytes": 1244,
        "installed": None,
    }
    assert missing.status_code == 502 and "not found" in missing.json()["error"]["message"]


async def test_inspect_rejects_mismatched_url(client, admin):
    response = await client.get(
        "/api/v1/admin/models/inspect",
        headers=admin,
        params={"task": "tts", "provider": "huggingface", "repository_url": "https://ollama.com/library/m"},
    )
    assert response.status_code == 422


async def test_register_by_repository_url_and_list_shows_location_and_size(app, client, admin):
    runtime = app.state.plugins.loaded["tts"].instance.runtime
    files = runtime.settings.models_dir / "tts" / "org" / "tts-model"
    files.mkdir(parents=True)
    (files / "weights.bin").write_bytes(b"x" * 1234)
    created = await client.post(
        "/api/v1/admin/models",
        headers=admin,
        json={
            "name": "tts-x",
            "task": "tts",
            "provider": "huggingface",
            "backend": "mlx_audio",
            "repository_url": "https://huggingface.co/org/tts-model",
        },
    )
    assert created.status_code == 201
    body = created.json()
    assert body["source_ref"] == "org/tts-model" and body["repository_url"] == "https://huggingface.co/org/tts-model"
    listing = (await client.get("/api/v1/admin/models", headers=admin)).json()
    assert listing[0]["size_bytes"] == 1234


async def test_synced_ollama_models_get_repository_url(app, client, admin):
    from tests.conftest import install_ollama_model

    install_ollama_model(app, "qwen3:4b")
    install_ollama_model(app, "someone/thing:1b")
    listing = {m["name"]: m for m in (await client.get("/api/v1/admin/models", headers=admin)).json()}
    assert listing["qwen3:4b"]["repository_url"] == "https://ollama.com/library/qwen3:4b"
    assert listing["someone/thing:1b"]["repository_url"] == "https://ollama.com/someone/thing:1b"
