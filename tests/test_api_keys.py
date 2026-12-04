import uuid
from datetime import UTC, datetime, timedelta

from tests.conftest import add_model, create_api_key, make_user, start_model


async def _create_key(client, headers, app, service="llm", **body):
    return await create_api_key(client, headers, app, service, **body)


async def test_key_secret_shown_once_and_stored_hashed(app, client, staff):
    _, headers = staff
    created = await _create_key(client, headers, app)
    assert created.status_code == 201
    secret = created.json()["key"]
    assert secret.startswith("vk_")
    listed = (await client.get("/api/v1/me/api-keys", headers=headers)).json()
    assert "key" not in listed[0] and secret not in str(listed)
    async with app.state.db.session() as session:
        from sqlalchemy import select

        from app.db.models import ApiKey

        stored = (await session.scalars(select(ApiKey))).one()
        assert secret not in (stored.key_hash, stored.prefix) and len(stored.key_hash) == 64


async def test_key_cannot_exceed_owner_grants(app, client):
    await make_user(app, "limited@example.com", grants=("llm",))
    headers = {
        "Authorization": "Bearer "
        + (
            await client.post("/api/v1/auth/login", json={"email": "limited@example.com", "password": "Passw0rd-long!"})
        ).json()["access_token"]
    }
    denied = await _create_key(client, headers, app, "tts")
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "service_not_granted"


async def test_key_authenticates_service_routes_only(app, client, staff):
    _, headers = staff
    await add_model(app, "qwen3:4b", "llm", started=False)
    secret = (await _create_key(client, headers, app)).json()["key"]
    key_headers = {"Authorization": f"Bearer {secret}"}
    models = await client.get("/v1/models", headers=key_headers)
    assert models.status_code == 200 and [m["id"] for m in models.json()["data"]] == ["qwen3:4b"]
    manage = await client.get("/api/v1/me/api-keys", headers=key_headers)
    assert manage.status_code == 401 and manage.json()["error"]["code"] == "api_key_not_allowed"


async def test_key_scope_limits_services(app, client, staff):
    _, headers = staff
    await add_model(app, "voice", "tts", started=False)
    secret = (await _create_key(client, headers, app, "llm")).json()["key"]
    response = await client.get("/api/v1/tts/voices", headers={"Authorization": f"Bearer {secret}"})
    assert response.status_code == 403 and response.json()["error"]["code"] == "service_not_in_key_scope"


async def test_revoked_and_expired_keys_rejected(app, client, staff):
    _, headers = staff
    created = (await _create_key(client, headers, app)).json()
    key_headers = {"Authorization": f"Bearer {created['key']}"}
    assert (await client.get("/v1/models", headers=key_headers)).status_code == 200
    assert (await client.delete(f"/api/v1/me/api-keys/{created['id']}", headers=headers)).status_code == 200
    assert (await client.get("/v1/models", headers=key_headers)).status_code == 401

    expired = (await _create_key(client, headers, app, name="short")).json()
    from sqlalchemy import update

    from app.db.models import ApiKey

    async with app.state.db.session() as session:
        await session.execute(
            update(ApiKey)
            .where(ApiKey.prefix == expired["prefix"])
            .values(expires_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await session.commit()
    assert (await client.get("/v1/models", headers={"Authorization": f"Bearer {expired['key']}"})).status_code == 401


async def test_invalid_key_attempts_audited_and_throttled(client, admin):
    for _ in range(21):
        response = await client.get("/v1/models", headers={"Authorization": "Bearer vk_deadbeef_wrongsecret"})
    assert response.status_code == 429
    audit = await client.get("/api/v1/admin/audit", headers=admin, params={"action": "api_key.auth_failed"})
    assert len(audit.json()["items"]) == 20


async def test_staff_cannot_touch_other_users_keys_admin_can(app, client, staff, admin):
    _, staff_headers = staff
    created = (await _create_key(client, staff_headers, app)).json()
    other = await make_user(app, "other@example.com")
    other_headers = {
        "Authorization": "Bearer "
        + (
            await client.post("/api/v1/auth/login", json={"email": "other@example.com", "password": "Passw0rd-long!"})
        ).json()["access_token"]
    }
    assert (await client.delete(f"/api/v1/me/api-keys/{created['id']}", headers=other_headers)).status_code == 404
    assert (await client.get(f"/api/v1/admin/users/{other.id}/api-keys", headers=other_headers)).status_code == 403
    revoked = await client.delete(f"/api/v1/admin/api-keys/{created['id']}", headers=admin)
    assert revoked.status_code == 200 and revoked.json()["revoked_at"]


async def test_key_is_bound_to_one_service_and_the_selected_started_models(app, client, staff):
    _, headers = staff
    chosen = await start_model(app, "llm", "qwen3:4b")
    await start_model(app, "llm", "other:1b")
    created = (
        await client.post(
            "/api/v1/me/api-keys", headers=headers, json={"name": "k", "service": "llm", "model_ids": [chosen]}
        )
    ).json()
    assert created["services"] == ["llm"] and created["restricted"] is True
    assert [m["name"] for m in created["models"]] == ["qwen3:4b"]
    key_headers = {"Authorization": f"Bearer {created['key']}"}
    assert [m["id"] for m in (await client.get("/v1/models", headers=key_headers)).json()["data"]] == ["qwen3:4b"]
    denied = await client.post(
        "/v1/chat/completions",
        headers=key_headers,
        json={"model": "other:1b", "messages": [{"role": "user", "content": "x"}]},
    )
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "model_not_allowed"


async def test_key_creation_rejects_unstarted_unknown_and_wrong_service_models(app, client, staff):
    _, headers = staff
    started = await start_model(app, "llm", "qwen3:4b")
    stopped = await add_model(app, "idle:1b", "llm", default=False, started=False)
    voice = await start_model(app, "tts")

    async def attempt(service, ids):
        return await client.post(
            "/api/v1/me/api-keys", headers=headers, json={"name": "k", "service": service, "model_ids": ids}
        )

    not_started = await attempt("llm", [stopped])
    assert not_started.status_code == 409 and not_started.json()["error"]["code"] == "model_not_started"
    for service, ids in (("llm", [9999]), ("llm", [voice]), ("tts", [started])):
        response = await attempt(service, ids)
        assert response.status_code == 404 and response.json()["error"]["code"] == "model_not_available"
    assert (await attempt("llm", [])).status_code == 422
    legacy = await client.post("/api/v1/me/api-keys", headers=headers, json={"name": "k", "services": ["llm"]})
    assert legacy.status_code == 422


async def test_key_cannot_select_models_the_owner_is_not_granted(app, client):
    from app.db.models import ServiceGrant

    user = await make_user(app, "scoped@example.com", grants=())
    async with app.state.db.session() as session:
        session.add(ServiceGrant(user_id=user.id, service="llm", all_models=False))
        await session.commit()
    model_id = await start_model(app, "llm", "qwen3:4b")
    headers = {
        "Authorization": "Bearer "
        + (
            await client.post("/api/v1/auth/login", json={"email": "scoped@example.com", "password": "Passw0rd-long!"})
        ).json()["access_token"]
    }
    response = await client.post(
        "/api/v1/me/api-keys", headers=headers, json={"name": "k", "service": "llm", "model_ids": [model_id]}
    )
    assert response.status_code == 404


async def test_started_filter_lists_only_running_models(app, client, staff):
    _, headers = staff
    await add_model(app, "idle:1b", "llm", default=False, started=False)
    await start_model(app, "llm", "qwen3:4b")
    everything = (await client.get("/api/v1/me/models", headers=headers, params={"task": "llm"})).json()
    started = (await client.get("/api/v1/me/models", headers=headers, params={"task": "llm", "started": True})).json()
    assert {m["name"] for m in everything} == {"idle:1b", "qwen3:4b"}
    assert [m["name"] for m in started] == ["qwen3:4b"]


async def test_only_revoked_keys_can_be_deleted_and_logs_are_kept(app, client, staff, admin):
    _, headers = staff
    created = (await _create_key(client, headers, app)).json()
    path = f"/api/v1/me/api-keys/{created['id']}/permanent"
    blocked = await client.delete(path, headers=headers)
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "api_key_not_revoked"

    await client.delete(f"/api/v1/me/api-keys/{created['id']}", headers=headers)
    other = await make_user(app, "other@example.com")
    other_headers = {
        "Authorization": "Bearer "
        + (
            await client.post("/api/v1/auth/login", json={"email": "other@example.com", "password": "Passw0rd-long!"})
        ).json()["access_token"]
    }
    assert other.id and (await client.delete(path, headers=other_headers)).status_code == 404
    assert (await client.delete(path, headers=headers)).status_code == 204
    assert (await client.get("/api/v1/me/api-keys", headers=headers)).json() == []
    assert (await client.delete(path, headers=headers)).status_code == 404
    audit = await client.get("/api/v1/admin/audit", headers=admin, params={"action": "api_key.deleted"})
    assert len(audit.json()["items"]) == 1


async def test_owner_can_reveal_key_which_is_stored_encrypted(app, client, staff):
    _, headers = staff
    created = (await _create_key(client, headers, app)).json()
    revealed = await client.get(f"/api/v1/me/api-keys/{created['id']}/reveal", headers=headers)
    assert revealed.status_code == 200 and revealed.json() == {"key": created["key"]}
    assert revealed.headers["cache-control"] == "no-store"
    async with app.state.db.session() as session:
        from sqlalchemy import select
        from sqlalchemy.orm import undefer

        from app.db.models import ApiKey

        stored = (await session.scalars(select(ApiKey).options(undefer(ApiKey.key_encrypted)))).one()
        assert created["key"] not in stored.key_encrypted


async def test_reveal_is_owner_only_and_refused_for_revoked_or_legacy_keys(app, client, staff, admin):
    _, headers = staff
    created = (await _create_key(client, headers, app)).json()
    url = f"/api/v1/me/api-keys/{created['id']}/reveal"
    other = await client.get(url, headers=admin)
    assert other.status_code == 404 and other.json()["error"]["code"] == "api_key_not_found"
    assert (await client.get(url, headers={"Authorization": f"Bearer {created['key']}"})).status_code == 401
    async with app.state.db.session() as session:
        from app.db.models import ApiKey

        (await session.get(ApiKey, uuid.UUID(created["id"]))).key_encrypted = None
        await session.commit()
    legacy = await client.get(url, headers=headers)
    assert legacy.status_code == 409 and legacy.json()["error"]["code"] == "api_key_not_recoverable"
    await client.delete(f"/api/v1/me/api-keys/{created['id']}", headers=headers)
    revoked = await client.get(url, headers=headers)
    assert revoked.status_code == 409 and revoked.json()["error"]["code"] == "api_key_revoked"
