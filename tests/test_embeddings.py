import base64
import struct

import pytest
from sqlalchemy import select
from voice_ollama.core.client import OllamaError

from app.db.models import AIModel, ModelStatus, RequestLog, ServiceGrant
from tests.conftest import add_model, create_api_key, login, make_user

REF = "nomic-embed-text:latest"


async def _add(app) -> int:
    app.state.plugins.loaded["llm"].instance.runtime._cli.installed_names.append(REF)
    async with app.state.db.session() as session:
        model = AIModel(
            name="nomic-embed-text",
            task="embed",
            provider="ollama",
            backend="ollama",
            source_ref=REF,
            status=ModelStatus.DOWNLOADED,
            is_default=True,
        )
        session.add(model)
        await session.commit()
        return model.id


async def _person(app, client, grants=("embed",)):
    user = await make_user(app, "dev@example.com", grants=grants)
    return user, await login(client, "dev@example.com")


async def _start(client, admin, model_id: int) -> None:
    response = await client.post(f"/api/v1/admin/models/{model_id}/load", headers=admin)
    assert response.status_code < 300, response.text


async def test_start_stop_and_embed(app, client, admin):
    model_id = await _add(app)
    cli = app.state.plugins.loaded["embed"].instance.runtime._cli
    _, headers = await _person(app, client)
    stopped = await client.post("/v1/embeddings", headers=headers, json={"input": "hi"})
    assert stopped.status_code == 409 and stopped.json()["error"]["code"] == "model_not_started"

    await _start(client, admin, model_id)
    assert cli.running_names == [REF]
    response = await client.post("/v1/embeddings", headers=headers, json={"input": ["a", "b"]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["model"] == "nomic-embed-text" and body["usage"] == {"prompt_tokens": 2, "total_tokens": 2}
    assert body["data"][0] == {"object": "embedding", "index": 0, "embedding": [0.5, -1.0]}
    encoded = await client.post("/v1/embeddings", headers=headers, json={"input": "a", "encoding_format": "base64"})
    assert struct.unpack("<2f", base64.b64decode(encoded.json()["data"][0]["embedding"])) == (0.5, -1.0)
    native = await client.post("/api/v1/embed", headers=headers, json={"input": "a", "model": "nomic-embed-text"})
    assert native.json()["embeddings"] == [[0.5, -1.0]]

    async with app.state.db.session() as session:
        logs = (await session.scalars(select(RequestLog).where(RequestLog.status_code == 200))).all()
    assert {log.service for log in logs} == {"embed"} and sum(log.prompt_tokens for log in logs) == 6

    assert (await client.post(f"/api/v1/admin/models/{model_id}/unload", headers=admin)).status_code < 300
    assert cli.running_names == []


async def test_access_needs_the_embed_grant_and_keys_are_scoped(app, client, admin):
    await _start(client, admin, await _add(app))
    user, headers = await _person(app, client, grants=("llm",))
    denied = await client.post("/v1/embeddings", headers=headers, json={"input": "a"})
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "service_not_allowed"
    llm_key = (await create_api_key(client, headers, app, "llm")).json()["key"]
    scoped = await client.post("/v1/embeddings", headers={"Authorization": f"Bearer {llm_key}"}, json={"input": "a"})
    assert scoped.status_code == 403 and scoped.json()["error"]["code"] == "service_not_in_key_scope"

    async with app.state.db.session() as session:
        session.add(ServiceGrant(user_id=user.id, service="embed", all_models=True))
        model = await session.scalar(select(AIModel).where(AIModel.task == "embed"))
        await session.commit()
    created = await client.post(
        "/api/v1/me/api-keys", headers=headers, json={"name": "e", "service": "embed", "model_ids": [model.id]}
    )
    assert created.status_code == 201, created.text
    key = {"Authorization": f"Bearer {created.json()['key']}"}
    assert (await client.post("/v1/embeddings", headers=key, json={"input": "a"})).status_code == 200


@pytest.mark.parametrize(
    "body", [{"input": ""}, {"input": []}, {"input": [1, 2]}, {"input": "a", "encoding_format": "hex"}]
)
async def test_invalid_requests(client, admin, body):
    assert (await client.post("/v1/embeddings", headers=admin, json=body)).status_code == 422


async def test_quota(app, client, admin):
    await _start(client, admin, await _add(app))
    user, headers = await _person(app, client)
    quota = await client.put(
        f"/api/v1/admin/users/{user.id}/quotas",
        headers=admin,
        json=[{"service": "embed", "unit": "tokens", "monthly_limit": 1}],
    )
    assert quota.status_code == 200, quota.text
    assert (await client.post("/v1/embeddings", headers=headers, json={"input": "a"})).status_code == 200
    over = await client.post("/v1/embeddings", headers=headers, json={"input": "a"})
    assert over.status_code == 429 and over.json()["error"]["code"] == "quota_exceeded"


@pytest.mark.parametrize(("status", "expected"), [(400, 400), (500, 502), (None, 502)])
async def test_backend_errors(app, client, admin, monkeypatch, status, expected):
    await _start(client, admin, await _add(app))

    async def fail(payload):
        raise OllamaError("boom", status)

    monkeypatch.setattr(app.state.plugins.loaded["embed"].instance.runtime._client, "embed", fail)
    response = await client.post("/v1/embeddings", headers=admin, json={"input": "a"})
    assert response.status_code == expected and "boom" not in response.text


async def test_sync_registers_and_reclassifies_by_capability(app, client, admin):
    cli = app.state.plugins.loaded["llm"].instance.runtime._cli
    wrong = await add_model(app, "nomic-embed-text", "llm", default=True, started=False)
    async with app.state.db.session() as session:
        (await session.get(AIModel, wrong)).source_ref = "nomic-embed-text:latest"
        await session.commit()
    cli.installed_names[:] = [REF, "other-embed:latest", "qwen3:4b"]

    result = (await client.post("/api/v1/admin/models/sync", headers=admin)).json()
    assert result["reclassified"] == ["nomic-embed-text"]
    assert sorted(result["registered"]) == ["other-embed:latest", "qwen3:4b"]
    async with app.state.db.session() as session:
        models = {m.name: m for m in await session.scalars(select(AIModel))}
    assert {name: m.task for name, m in models.items()} == {
        "nomic-embed-text": "embed",
        "other-embed:latest": "embed",
        "qwen3:4b": "llm",
    }
    assert models["nomic-embed-text"].id == wrong and models["nomic-embed-text"].is_default is False
    again = (await client.post("/api/v1/admin/models/sync", headers=admin)).json()
    assert not any(again.values())


async def test_unknown_capabilities_never_move_models(app, client, admin, monkeypatch):
    model_id = await _add(app)

    async def unreachable(model):
        raise OllamaError("down")

    for service in ("llm", "embed"):
        runtime = app.state.plugins.loaded[service].instance.runtime
        runtime._embedding_only.clear()
        monkeypatch.setattr(runtime._client, "capabilities", unreachable)
    result = await client.post("/api/v1/admin/models/sync", headers=admin)
    assert result.status_code == 200 and not any(result.json().values())
    async with app.state.db.session() as session:
        assert (await session.get(AIModel, model_id)).task == "embed"


async def test_portal_offers_embeddings_where_relevant(app, client, admin):
    await _start(client, admin, await _add(app))
    await client.post("/portal/login", data={"email": "admin@example.com", "password": "Passw0rd-long!"})
    assert 'value="embed"' in (await client.get("/portal/keys")).text
    assert "nomic-embed-text" not in (await client.get("/portal/playground")).text
    assert "<option>embed</option>" in (await client.get("/portal/analytics")).text
