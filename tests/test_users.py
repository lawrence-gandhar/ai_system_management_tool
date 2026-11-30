from tests.conftest import add_model, make_user


async def test_staff_blocked_from_admin_routes(client, staff):
    _, headers = staff
    for method, path in [
        ("GET", "/api/v1/admin/users"),
        ("GET", "/api/v1/admin/models"),
        ("GET", "/api/v1/admin/analytics/summary"),
        ("GET", "/api/v1/admin/audit"),
        ("GET", "/api/v1/admin/logs"),
        ("GET", "/api/v1/admin/plugins"),
        ("GET", "/api/v1/admin/jobs"),
        ("GET", "/api/v1/ollama/health"),
        ("POST", "/api/v1/admin/models/1/load"),
        ("POST", "/api/v1/admin/models/1/download"),
        ("DELETE", "/api/v1/admin/models/1"),
    ]:
        response = await client.request(method, path, headers=headers)
        assert response.status_code == 403, path
        assert response.json()["error"]["code"] == "forbidden"


async def test_unauthenticated_requests_rejected(client):
    for path in ["/api/v1/admin/users", "/api/v1/me/models", "/v1/models", "/api/v1/tts/voices"]:
        assert (await client.get(path)).status_code == 401


async def test_admin_user_lifecycle(client, admin):
    created = await client.post(
        "/api/v1/admin/users",
        headers=admin,
        json={"email": "New@Example.com", "full_name": "New", "role": "staff", "password": "Sup3r-secret-pass"},
    )
    assert created.status_code == 201
    user = created.json()
    assert user["email"] == "new@example.com" and user["must_change_password"] is True
    assert "hashed_password" not in created.text and "Sup3r" not in created.text
    duplicate = await client.post(
        "/api/v1/admin/users",
        headers=admin,
        json={"email": "new@example.com", "full_name": "x", "role": "staff", "password": "Sup3r-secret-pass"},
    )
    assert duplicate.status_code == 409
    listing = await client.get("/api/v1/admin/users", headers=admin, params={"q": "new"})
    assert listing.json()["total"] == 1
    reset = await client.post(
        f"/api/v1/admin/users/{user['id']}/reset-password", headers=admin, json={"password": "Brand-new-pass-1"}
    )
    assert reset.status_code == 204


async def test_last_admin_cannot_be_demoted_or_deactivated(app, client, admin):
    me = (await client.get("/api/v1/auth/me", headers=admin)).json()
    for patch in ({"role": "staff"}, {"is_active": False}):
        response = await client.patch(f"/api/v1/admin/users/{me['id']}", headers=admin, json=patch)
        assert response.status_code == 409 and response.json()["error"]["code"] == "last_admin"


async def test_role_change_invalidates_sessions(app, client, admin):
    user = await make_user(app, "other@example.com", "admin")
    other = await client.post("/api/v1/auth/login", json={"email": "other@example.com", "password": "Passw0rd-long!"})
    headers = {"Authorization": f"Bearer {other.json()['access_token']}"}
    await client.patch(f"/api/v1/admin/users/{user.id}", headers=admin, json={"role": "staff"})
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_grants_validate_models_and_replace(app, client, admin):
    user = await make_user(app, "g@example.com", grants=())
    llm_id = await add_model(app, "m1", "llm")
    tts_id = await add_model(app, "t1", "tts")
    url = f"/api/v1/admin/users/{user.id}/grants"
    bad = await client.put(url, headers=admin, json=[{"service": "llm", "model_ids": [tts_id]}])
    assert bad.status_code == 422
    duplicate = await client.put(url, headers=admin, json=[{"service": "llm"}, {"service": "llm"}])
    assert duplicate.status_code == 422
    good = await client.put(
        url, headers=admin, json=[{"service": "llm", "model_ids": [llm_id]}, {"service": "tts", "all_models": True}]
    )
    assert good.status_code == 200
    assert {g["service"]: (g["all_models"], g["model_ids"]) for g in good.json()} == {
        "llm": (False, [llm_id]),
        "tts": (True, []),
    }


async def test_quota_unit_must_match_service(app, client, admin):
    user = await make_user(app, "q@example.com")
    url = f"/api/v1/admin/users/{user.id}/quotas"
    assert (
        await client.put(url, headers=admin, json=[{"service": "tts", "unit": "tokens", "monthly_limit": 10}])
    ).status_code == 422
    ok = await client.put(url, headers=admin, json=[{"service": "llm", "unit": "tokens", "monthly_limit": 10}])
    assert ok.status_code == 200 and ok.json()[0]["remaining"] == 10


async def test_admin_actions_are_audited(client, admin):
    await client.post(
        "/api/v1/admin/users",
        headers=admin,
        json={"email": "audit@example.com", "full_name": "A", "role": "staff", "password": "Sup3r-secret-pass"},
    )
    audit = await client.get("/api/v1/admin/audit", headers=admin, params={"action": "user.created"})
    assert audit.json()["items"]


async def test_cli_reset_password_sets_temporary_password_and_unlocks(app, client):
    from app.cli import _reset_password
    from tests.conftest import PASSWORD

    user = await make_user(app, "locked@example.com", "admin")
    async with app.state.db.session() as session:
        db_user = await session.get(type(user), user.id)
        db_user.failed_login_count = 4
        await session.commit()
        await _reset_password(session, "Locked@Example.com", "x")
    login = await client.post("/api/v1/auth/login", json={"email": "locked@example.com", "password": "x"})
    assert login.status_code == 200 and login.json()["must_change_password"] is True
    old = await client.post("/api/v1/auth/login", json={"email": "locked@example.com", "password": PASSWORD})
    assert old.status_code == 401
