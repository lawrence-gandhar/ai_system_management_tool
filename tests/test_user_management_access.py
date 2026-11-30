import pytest

from tests.conftest import PASSWORD, add_model, login, make_user

PORTAL_HEADERS = {"HX-Request": "true"}


async def _deactivate(client, admin, user):
    response = await client.patch(f"/api/v1/admin/users/{user.id}", headers=admin, json={"is_active": False})
    assert response.status_code == 200 and response.json()["is_active"] is False


async def test_inactive_user_can_be_edited_through_the_api(app, client, admin):
    user = await make_user(app, "idle@example.com")
    model_id = await add_model(app, "qwen3:4b", "llm")
    await _deactivate(client, admin, user)
    url = f"/api/v1/admin/users/{user.id}"
    edited = await client.patch(
        url, headers=admin, json={"email": "renamed@example.com", "full_name": "Renamed", "role": "admin"}
    )
    assert (
        edited.status_code == 200 and edited.json()["email"] == "renamed@example.com" and not edited.json()["is_active"]
    )
    assert (
        await client.post(f"{url}/reset-password", headers=admin, json={"password": "Brand-new-pass-1"})
    ).status_code == 204
    assert (await client.post(f"{url}/unlock", headers=admin)).status_code == 200
    assert (await client.put(f"{url}/rate-limit", headers=admin, json={"rpm": 5})).status_code == 200
    grants = await client.put(url + "/grants", headers=admin, json=[{"service": "llm", "model_ids": [model_id]}])
    assert grants.status_code == 200
    quotas = await client.put(
        url + "/quotas", headers=admin, json=[{"service": "llm", "unit": "tokens", "monthly_limit": 9}]
    )
    assert quotas.status_code == 200
    assert (await client.patch(url, headers=admin, json={"is_active": True})).json()["is_active"] is True


async def test_inactive_user_can_be_deleted_through_the_api(app, client, admin):
    user = await make_user(app, "idle@example.com")
    await _deactivate(client, admin, user)
    assert (await client.delete(f"/api/v1/admin/users/{user.id}?mode=permanent", headers=admin)).status_code == 204
    assert (await client.get(f"/api/v1/admin/users/{user.id}", headers=admin)).status_code == 404


async def test_inactive_users_are_listed_and_filterable(app, client, admin):
    user = await make_user(app, "idle@example.com")
    await make_user(app, "busy@example.com")
    await _deactivate(client, admin, user)
    everyone = (await client.get("/api/v1/admin/users", headers=admin)).json()
    assert {u["email"] for u in everyone["items"]} == {"admin@example.com", "idle@example.com", "busy@example.com"}
    inactive = (await client.get("/api/v1/admin/users", headers=admin, params={"status": "inactive"})).json()
    assert [u["email"] for u in inactive["items"]] == ["idle@example.com"]


async def test_inactive_user_in_the_portal(app, client):
    await make_user(app, "admin@example.com", "admin")
    user = await make_user(app, "idle@example.com")
    await client.post("/portal/login", data={"email": "admin@example.com", "password": PASSWORD})
    headers = {"X-CSRF-Token": client.cookies["csrf_token"], **PORTAL_HEADERS}
    data = {"email": "idle@example.com", "full_name": "Idle", "role": "staff"}
    assert "Profile updated" in (await client.post(f"/portal/users/{user.id}/profile", data=data, headers=headers)).text
    assert "inactive" in (await client.get("/portal/users/table")).text
    page = (await client.get(f"/portal/users/{user.id}")).text
    assert "Delete user" in page and 'name="email"' in page
    renamed = {**data, "email": "idle2@example.com"}
    assert (
        "Profile updated" in (await client.post(f"/portal/users/{user.id}/profile", data=renamed, headers=headers)).text
    )
    deleted = await client.delete(f"/portal/users/{user.id}", headers=headers)
    assert deleted.headers["HX-Redirect"] == "/portal/users"
    assert "idle2@example.com" not in (await client.get("/portal/users/table")).text


USER_MANAGEMENT_API = [
    ("GET", "/api/v1/admin/users", None),
    (
        "POST",
        "/api/v1/admin/users",
        {"email": "x@example.com", "full_name": "X", "role": "staff", "password": "Passw0rd-long!"},
    ),
    ("GET", "/api/v1/admin/users/{id}", None),
    ("PATCH", "/api/v1/admin/users/{id}", {"full_name": "Y"}),
    ("DELETE", "/api/v1/admin/users/{id}?mode=permanent", None),
    ("DELETE", "/api/v1/admin/users/{id}?mode=soft", None),
    ("POST", "/api/v1/admin/users/{id}/restore", None),
    ("POST", "/api/v1/admin/users/{id}/reset-password", {"password": "Passw0rd-long!"}),
    ("POST", "/api/v1/admin/users/{id}/unlock", None),
    ("PUT", "/api/v1/admin/users/{id}/rate-limit", {"rpm": 1}),
    ("GET", "/api/v1/admin/users/{id}/grants", None),
    ("PUT", "/api/v1/admin/users/{id}/grants", []),
    ("GET", "/api/v1/admin/users/{id}/quotas", None),
    ("PUT", "/api/v1/admin/users/{id}/quotas", []),
    ("GET", "/api/v1/admin/users/{id}/api-keys", None),
]


@pytest.mark.parametrize(("method", "path", "body"), USER_MANAGEMENT_API)
async def test_staff_cannot_use_any_user_management_endpoint(app, client, staff, method, path, body):
    user, headers = staff
    target = await make_user(app, "target@example.com")
    response = await client.request(method, path.format(id=target.id), headers=headers, json=body)
    assert response.status_code == 403 and response.json()["error"]["code"] == "forbidden"
    assert (await client.get(f"/api/v1/admin/users/{user.id}", headers=headers)).status_code == 403


async def test_staff_cannot_use_user_management_in_the_portal(app, client):
    target = await make_user(app, "target@example.com")
    await make_user(app, "s@example.com")
    await client.post("/portal/login", data={"email": "s@example.com", "password": PASSWORD})
    headers = {"X-CSRF-Token": client.cookies["csrf_token"], **PORTAL_HEADERS}
    data = {"email": "x@example.com", "full_name": "X", "role": "admin"}
    calls = [
        client.get("/portal/users", headers=PORTAL_HEADERS),
        client.get("/portal/users/table", headers=PORTAL_HEADERS),
        client.get(f"/portal/users/{target.id}", headers=PORTAL_HEADERS),
        client.post("/portal/users", data={**data, "password": "Passw0rd-long!"}, headers=headers),
        client.post(f"/portal/users/{target.id}/profile", data=data, headers=headers),
        client.post(f"/portal/users/{target.id}/password", data={"password": "Passw0rd-long!"}, headers=headers),
        client.post(f"/portal/users/{target.id}/unlock", headers=headers),
        client.post(f"/portal/users/{target.id}/rate-limit", data={"rpm": "1"}, headers=headers),
        client.post(f"/portal/users/{target.id}/grants", data={"svc_llm": "on"}, headers=headers),
        client.post(f"/portal/users/{target.id}/quotas", data={}, headers=headers),
        client.delete(f"/portal/users/{target.id}", headers=headers),
    ]
    for call in calls:
        response = await call
        assert "admin role required" in response.text and "HX-Redirect" not in response.headers
    assert (
        await client.get(f"/api/v1/admin/users/{target.id}", headers=await login(client, "s@example.com"))
    ).status_code == 403


async def test_inactive_or_demoted_admin_loses_user_management(app, client, admin):
    other = await make_user(app, "second@example.com", "admin")
    token = await login(client, "second@example.com")
    assert (await client.get("/api/v1/admin/users", headers=token)).status_code == 200
    await client.patch(f"/api/v1/admin/users/{other.id}", headers=admin, json={"role": "staff"})
    assert (await client.get("/api/v1/admin/users", headers=token)).status_code == 401
    again = await login(client, "second@example.com")
    assert (await client.get("/api/v1/admin/users", headers=again)).status_code == 403
