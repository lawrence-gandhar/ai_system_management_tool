from tests.conftest import PASSWORD, login, make_user, start_model


async def test_login_success_and_me(app, client):
    await make_user(app, "a@example.com", "admin")
    headers = await login(client, "a@example.com")
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["role"] == "admin"


async def test_invalid_credentials_are_generic(app, client):
    await make_user(app, "a@example.com")
    wrong = await client.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "nope"})
    unknown = await client.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"]["code"] == unknown.json()["error"]["code"] == "invalid_credentials"


async def test_lockout_after_failed_attempts(app, client):
    await make_user(app, "a@example.com")
    for _ in range(3):
        await client.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "bad"})
    locked = await client.post("/api/v1/auth/login", json={"email": "a@example.com", "password": PASSWORD})
    assert locked.status_code == 429 and locked.json()["error"]["code"] == "account_locked"


async def test_forced_password_change_blocks_other_endpoints(app, client):
    await make_user(app, "a@example.com", must_change=True)
    headers = await login(client, "a@example.com")
    assert (await client.get("/api/v1/me/models", headers=headers)).json()["error"][
        "code"
    ] == "password_change_required"
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    changed = await client.post(
        "/api/v1/auth/password",
        headers=headers,
        json={"current_password": PASSWORD, "new_password": "An0ther-long-pass"},
    )
    assert changed.status_code == 200 and not changed.json()["must_change_password"]
    new_headers = {"Authorization": f"Bearer {changed.json()['access_token']}"}
    assert (await client.get("/api/v1/me/models", headers=new_headers)).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_password_has_no_minimum_length_but_not_empty_or_oversized(app, client):
    await make_user(app, "a@example.com")
    headers = await login(client, "a@example.com")

    def change(current, new):
        return client.post(
            "/api/v1/auth/password", headers=headers, json={"current_password": current, "new_password": new}
        )

    assert (await change(PASSWORD, "")).status_code == 422
    assert (await change(PASSWORD, "x" * 129)).status_code == 422
    assert (await change(PASSWORD, "a")).status_code == 200


async def test_deactivated_user_token_rejected(app, client, admin):
    user = await make_user(app, "s@example.com")
    staff_headers = await login(client, "s@example.com")
    await client.patch(f"/api/v1/admin/users/{user.id}", headers=admin, json={"is_active": False})
    assert (await client.get("/api/v1/auth/me", headers=staff_headers)).status_code == 401


async def test_cookie_session_requires_csrf_on_writes(app, client):
    await make_user(app, "a@example.com")
    login_response = await client.post("/api/v1/auth/login", json={"email": "a@example.com", "password": PASSWORD})
    assert login_response.status_code == 200
    body = {"name": "k", "service": "llm", "model_ids": [await start_model(app, "llm")]}
    assert (await client.post("/api/v1/me/api-keys", json=body)).json()["error"]["code"] == "csrf_failed"
    ok = await client.post("/api/v1/me/api-keys", json=body, headers={"X-CSRF-Token": client.cookies["csrf_token"]})
    assert ok.status_code == 201


async def test_tampered_token_rejected(client):
    response = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer not.a.jwt"})
    assert response.status_code == 401
