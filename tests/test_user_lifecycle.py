from sqlalchemy import func, select

from app.db.models import ApiKey, Quota, RequestLog, ServiceGrant
from tests.conftest import PASSWORD, add_model, create_api_key, login, make_user


async def test_admin_can_change_email(app, client, admin):
    user = await make_user(app, "old@example.com")
    token = await login(client, "old@example.com")
    response = await client.patch(
        f"/api/v1/admin/users/{user.id}", headers=admin, json={"email": "New.Name@Example.com"}
    )
    assert response.status_code == 200 and response.json()["email"] == "new.name@example.com"
    assert (await client.get("/api/v1/auth/me", headers=token)).status_code == 401
    old = await client.post("/api/v1/auth/login", json={"email": "old@example.com", "password": PASSWORD})
    assert old.status_code == 401
    assert (await login(client, "new.name@example.com"))["Authorization"]


async def test_email_change_validation_and_conflicts(app, client, admin):
    user = await make_user(app, "a@example.com")
    await make_user(app, "taken@example.com")
    url = f"/api/v1/admin/users/{user.id}"
    assert (await client.patch(url, headers=admin, json={"email": "not-an-email"})).status_code == 422
    clash = await client.patch(url, headers=admin, json={"email": "TAKEN@example.com"})
    assert clash.status_code == 409 and clash.json()["error"]["code"] == "email_exists"
    assert (await client.get(url, headers=admin)).json()["email"] == "a@example.com"


async def test_email_change_is_audited_with_previous_value(app, client, admin):
    user = await make_user(app, "before@example.com")
    await client.patch(f"/api/v1/admin/users/{user.id}", headers=admin, json={"email": "after@example.com"})
    items = (await client.get("/api/v1/admin/audit", headers=admin, params={"action": "user.updated"})).json()["items"]
    assert items[0]["details"] == {"email": "after@example.com", "previous_email": "before@example.com"}


async def test_unchanged_email_keeps_sessions(app, client, admin):
    user = await make_user(app, "same@example.com")
    token = await login(client, "same@example.com")
    await client.patch(
        f"/api/v1/admin/users/{user.id}", headers=admin, json={"email": "same@example.com", "full_name": "X"}
    )
    assert (await client.get("/api/v1/auth/me", headers=token)).status_code == 200


async def test_delete_user_removes_account_but_keeps_history(app, client, admin):
    user = await make_user(app, "gone@example.com")
    await add_model(app, "voice", "tts")
    token = await login(client, "gone@example.com")
    key = (await create_api_key(client, token, app, "tts")).json()
    assert (await client.post("/api/v1/tts", headers=token, json={"text": "hello"})).status_code == 200
    await client.put(
        f"/api/v1/admin/users/{user.id}/quotas",
        headers=admin,
        json=[{"service": "tts", "unit": "characters", "monthly_limit": 100}],
    )

    assert (await client.delete(f"/api/v1/admin/users/{user.id}?mode=permanent", headers=admin)).status_code == 204

    assert (await client.get(f"/api/v1/admin/users/{user.id}", headers=admin)).status_code == 404
    assert (await client.get("/api/v1/auth/me", headers=token)).status_code == 401
    assert (
        await client.get("/api/v1/tts/voices", headers={"Authorization": f"Bearer {key['key']}"})
    ).status_code == 401
    assert (
        await client.post("/api/v1/auth/login", json={"email": "gone@example.com", "password": PASSWORD})
    ).status_code == 401
    async with app.state.db.session() as session:
        for table in (ApiKey, ServiceGrant, Quota):
            assert await session.scalar(select(func.count()).select_from(table).where(table.user_id == user.id)) == 0
        logs = (await session.scalars(select(RequestLog))).all()
        assert logs and all(entry.user_id is None for entry in logs)
    top = (await client.get("/api/v1/admin/analytics/top", headers=admin, params={"by": "user"})).json()
    assert top[0]["label"] == "(deleted)" and top[0]["requests"] == 1


async def test_delete_is_audited_with_the_email(app, client, admin):
    user = await make_user(app, "audited@example.com")
    await client.delete(f"/api/v1/admin/users/{user.id}?mode=permanent", headers=admin)
    entry = (await client.get("/api/v1/admin/audit", headers=admin, params={"action": "user.deleted"})).json()["items"][
        0
    ]
    assert entry["details"] == {"email": "audited@example.com", "role": "staff"} and entry["target_id"] == str(user.id)


async def test_cannot_delete_yourself_or_a_missing_user(client, admin):
    me = (await client.get("/api/v1/auth/me", headers=admin)).json()
    own = await client.delete(f"/api/v1/admin/users/{me['id']}?mode=permanent", headers=admin)
    assert own.status_code == 409 and own.json()["error"]["code"] == "cannot_delete_self"
    missing = await client.delete(
        "/api/v1/admin/users/00000000-0000-0000-0000-000000000000?mode=permanent", headers=admin
    )
    assert missing.status_code == 404


async def test_staff_cannot_edit_or_delete_users(app, client, staff):
    _, headers = staff
    other = await make_user(app, "victim@example.com")
    assert (await client.delete(f"/api/v1/admin/users/{other.id}?mode=permanent", headers=headers)).status_code == 403
    assert (
        await client.patch(f"/api/v1/admin/users/{other.id}", headers=headers, json={"email": "x@example.com"})
    ).status_code == 403


async def test_portal_profile_email_and_delete(app, client):
    await make_user(app, "admin@example.com", "admin")
    target = await make_user(app, "target@example.com")
    await client.post("/portal/login", data={"email": "admin@example.com", "password": PASSWORD})
    headers = {"X-CSRF-Token": client.cookies["csrf_token"], "HX-Request": "true"}
    page = (await client.get(f"/portal/users/{target.id}")).text
    assert 'name="email"' in page and "Delete user" in page
    data = {"email": "renamed@example.com", "full_name": "T", "role": "staff", "is_active": "true"}
    assert (
        "Profile updated" in (await client.post(f"/portal/users/{target.id}/profile", data=data, headers=headers)).text
    )
    clash = await client.post(
        f"/portal/users/{target.id}/profile", data={**data, "email": "admin@example.com"}, headers=headers
    )
    assert "already exists" in clash.text and clash.headers["HX-Retarget"] == "#flash"
    deleted = await client.delete(f"/portal/users/{target.id}", headers=headers)
    assert deleted.headers["HX-Redirect"] == "/portal/users"
    assert "renamed@example.com" not in (await client.get("/portal/users/table")).text


async def test_portal_hides_delete_for_own_account(app, client):
    admin_user = await make_user(app, "admin@example.com", "admin")
    await client.post("/portal/login", data={"email": "admin@example.com", "password": PASSWORD})
    assert "Delete user" not in (await client.get(f"/portal/users/{admin_user.id}")).text
