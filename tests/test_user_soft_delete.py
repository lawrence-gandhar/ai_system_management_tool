import pytest
from sqlalchemy import select

from app.db.models import ApiKey, RequestLog
from tests.conftest import PASSWORD, add_model, create_api_key, login, make_user


def users_url(user, suffix=""):
    return f"/api/v1/admin/users/{user.id}{suffix}"


async def _staff_with_activity(app, client):
    user = await make_user(app, "worker@example.com")
    await add_model(app, "voice", "tts")
    token = await login(client, "worker@example.com")
    key = (await create_api_key(client, token, app, "tts")).json()
    await client.post("/api/v1/tts", headers=token, json={"text": "hello"})
    return user, token, key


async def test_delete_requires_an_explicit_mode(app, client, admin):
    user = await make_user(app, "x@example.com")
    for query in ("", "?mode=maybe"):
        assert (await client.delete(users_url(user) + query, headers=admin)).status_code == 422
    assert (await client.get(users_url(user), headers=admin)).status_code == 200


async def test_soft_delete_blocks_access_but_keeps_data(app, client, admin):
    user, token, key = await _staff_with_activity(app, client)
    await client.put(
        users_url(user, "/quotas"),
        headers=admin,
        json=[{"service": "tts", "unit": "characters", "monthly_limit": 50}],
    )
    assert (await client.delete(users_url(user) + "?mode=soft", headers=admin)).status_code == 204

    record = (await client.get(users_url(user), headers=admin)).json()
    assert record["deleted_at"] and record["is_active"] is False
    assert (await client.get("/api/v1/auth/me", headers=token)).status_code == 401
    assert (
        await client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    ).status_code == 401
    assert (
        await client.get("/api/v1/tts/voices", headers={"Authorization": f"Bearer {key['key']}"})
    ).status_code == 401
    async with app.state.db.session() as session:
        assert (await session.scalar(select(ApiKey).where(ApiKey.user_id == user.id))).revoked_at is not None
        assert all(entry.user_id == user.id for entry in (await session.scalars(select(RequestLog))).all())
    assert (await client.get(users_url(user, "/grants"), headers=admin)).json()[0]["service"] == "llm"
    assert (await client.get(users_url(user, "/quotas"), headers=admin)).json()[0]["monthly_limit"] == 50
    audit = await client.get("/api/v1/admin/audit", headers=admin, params={"action": "user.soft_deleted"})
    assert audit.json()["items"][0]["details"] == {"email": user.email, "role": "staff"}


async def test_status_filter_and_default_listing(app, client, admin):
    active = await make_user(app, "active@example.com")
    inactive = await make_user(app, "inactive@example.com")
    deleted = await make_user(app, "deleted@example.com")
    await client.patch(users_url(inactive), headers=admin, json={"is_active": False})
    await client.delete(users_url(deleted) + "?mode=soft", headers=admin)

    async def emails(**params):
        items = (await client.get("/api/v1/admin/users", headers=admin, params=params)).json()["items"]
        return {u["email"] for u in items}

    assert await emails() == {"admin@example.com", active.email, inactive.email}
    assert await emails(status="active") == {"admin@example.com", active.email}
    assert await emails(status="inactive") == {inactive.email}
    assert await emails(status="deleted") == {deleted.email}
    assert (await client.get("/api/v1/admin/users", headers=admin, params={"status": "bogus"})).status_code == 422


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("PATCH", "", {"full_name": "X"}),
        ("POST", "/reset-password", {"password": "Brand-new-pass-1"}),
        ("POST", "/unlock", None),
        ("PUT", "/rate-limit", {"rpm": 3}),
        ("PUT", "/grants", []),
        ("PUT", "/quotas", []),
    ],
)
async def test_deleted_users_cannot_be_modified_until_restored(app, client, admin, method, suffix, body):
    user = await make_user(app, "frozen@example.com")
    await client.delete(users_url(user) + "?mode=soft", headers=admin)
    response = await client.request(method, users_url(user, suffix), headers=admin, json=body)
    assert response.status_code == 409 and response.json()["error"]["code"] == "user_deleted"


async def test_restore_brings_the_account_back(app, client, admin):
    user, token, key = await _staff_with_activity(app, client)
    await client.delete(users_url(user) + "?mode=soft", headers=admin)

    restored = await client.post(users_url(user, "/restore"), headers=admin)
    assert (
        restored.status_code == 200 and restored.json()["deleted_at"] is None and restored.json()["is_active"] is True
    )
    assert user.email in {u["email"] for u in (await client.get("/api/v1/admin/users", headers=admin)).json()["items"]}
    assert (await client.get("/api/v1/auth/me", headers=token)).status_code == 401
    fresh = await login(client, user.email)
    assert (await client.get("/api/v1/auth/me", headers=fresh)).status_code == 200
    assert (
        await client.get("/api/v1/tts/voices", headers={"Authorization": f"Bearer {key['key']}"})
    ).status_code == 401
    assert (await client.patch(users_url(user), headers=admin, json={"full_name": "Back"})).status_code == 200


async def test_soft_delete_and_restore_state_errors(app, client, admin):
    user = await make_user(app, "once@example.com")
    assert (await client.post(users_url(user, "/restore"), headers=admin)).json()["error"]["code"] == "not_deleted"
    await client.delete(users_url(user) + "?mode=soft", headers=admin)
    again = await client.delete(users_url(user) + "?mode=soft", headers=admin)
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_deleted"
    me = (await client.get("/api/v1/auth/me", headers=admin)).json()
    own = await client.delete(f"/api/v1/admin/users/{me['id']}?mode=soft", headers=admin)
    assert own.status_code == 409 and own.json()["error"]["code"] == "cannot_delete_self"


async def test_soft_deleted_email_stays_reserved_until_permanent_delete(app, client, admin):
    user = await make_user(app, "reserved@example.com")
    await client.delete(users_url(user) + "?mode=soft", headers=admin)
    body = {"email": user.email, "full_name": "New", "role": "staff", "password": PASSWORD}
    assert (await client.post("/api/v1/admin/users", headers=admin, json=body)).status_code == 409
    assert (await client.delete(users_url(user) + "?mode=permanent", headers=admin)).status_code == 204
    assert (await client.post("/api/v1/admin/users", headers=admin, json=body)).status_code == 201


async def test_portal_soft_delete_restore_and_filter(app, client):
    await make_user(app, "admin@example.com", "admin")
    target = await make_user(app, "target@example.com")
    await client.post("/portal/login", data={"email": "admin@example.com", "password": PASSWORD})
    headers = {"X-CSRF-Token": client.cookies["csrf_token"], "HX-Request": "true"}
    page = (await client.get(f"/portal/users/{target.id}")).text
    assert "Soft delete" in page and "Delete permanently" in page

    done = await client.post(f"/portal/users/{target.id}/soft-delete", headers=headers)
    assert done.headers["HX-Redirect"] == f"/portal/users/{target.id}"
    deleted_page = (await client.get(f"/portal/users/{target.id}")).text
    assert "This user was deleted" in deleted_page and "Restore user" in deleted_page
    assert (
        'name="email"' not in deleted_page
        and "Delete permanently" in deleted_page
        and ">Soft delete<" not in deleted_page
    )
    assert "target@example.com" not in (await client.get("/portal/users/table")).text
    only_deleted = (await client.get("/portal/users/table", params={"status": "deleted"})).text
    assert "target@example.com" in only_deleted and "deleted</span>" in only_deleted
    assert "Deleted" in (await client.get("/portal/users")).text

    restored = await client.post(f"/portal/users/{target.id}/restore", headers=headers)
    assert restored.headers["HX-Redirect"] == f"/portal/users/{target.id}"
    assert "target@example.com" in (await client.get("/portal/users/table", params={"status": "active"})).text
    assert 'name="email"' in (await client.get(f"/portal/users/{target.id}")).text
    bad = await client.get("/portal/users/table", params={"status": "bogus"}, headers={"HX-Request": "true"})
    assert bad.headers.get("HX-Retarget") == "#flash"
