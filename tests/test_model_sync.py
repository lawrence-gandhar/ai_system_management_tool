import json

import respx

from tests.conftest import PASSWORD, add_model, install_ollama_model, login, make_user

CHAT = "http://127.0.0.1:11434/api/chat"
DONE = {"message": {"role": "assistant", "content": "hi"}, "done": True, "prompt_eval_count": 1, "eval_count": 1}


def fake_cli(app):
    return app.state.plugins.loaded["llm"].instance.runtime._cli


async def test_installed_ollama_models_appear_without_registering(app, client, admin):
    install_ollama_model(app, "phi4-mini:latest")
    install_ollama_model(app, "qwen3:8b")
    models = (await client.get("/api/v1/admin/models", headers=admin)).json()
    assert {m["name"]: (m["task"], m["status"], m["provider"]) for m in models} == {
        "phi4-mini:latest": ("llm", "downloaded", "ollama"),
        "qwen3:8b": ("llm", "downloaded", "ollama"),
    }


async def test_staff_see_new_models_in_selection(app, client, staff):
    _, headers = staff
    assert (await client.get("/api/v1/me/models", headers=headers)).json() == []
    app.state.model_sync._last_run = float("-inf")
    install_ollama_model(app, "qwen3:4b")
    names = [m["name"] for m in (await client.get("/api/v1/me/models", headers=headers)).json()]
    assert names == ["qwen3:4b"]
    app.state.model_sync._last_run = float("-inf")
    listing = await client.get("/v1/models", headers=headers)
    assert [m["id"] for m in listing.json()["data"]] == ["qwen3:4b"]


async def test_model_pulled_after_startup_is_usable_by_name(app, client, staff):
    _, headers = staff
    app.state.model_sync._ttl_s = 0
    install_ollama_model(app, "qwen3:4b")
    app.state.plugins.loaded["llm"].instance.runtime._cli.running_names.append("qwen3:4b")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CHAT).respond(json=DONE)
        body = {"model": "qwen3:4b", "messages": [{"role": "user", "content": "x"}]}
        response = await client.post("/v1/chat/completions", headers=headers, json=body)
    assert response.status_code == 200
    assert json.loads(route.calls[0].request.content)["model"] == "qwen3:4b"


async def test_grants_still_limit_discovered_models(app, client, admin):
    user = await make_user(app, "limited@example.com", grants=())
    install_ollama_model(app, "qwen3:4b")
    await client.get("/api/v1/admin/models", headers=admin)
    headers = await login(client, "limited@example.com")
    assert (await client.get("/api/v1/me/models", headers=headers)).json() == []
    grants = [{"service": "llm", "all_models": True}]
    await client.put(f"/api/v1/admin/users/{user.id}/grants", headers=admin, json=grants)
    assert [m["name"] for m in (await client.get("/api/v1/me/models", headers=headers)).json()] == ["qwen3:4b"]


async def test_model_removed_from_ollama_becomes_unavailable_then_returns(app, client, admin, staff):
    _, headers = staff
    install_ollama_model(app, "qwen3:4b")
    await client.get("/api/v1/admin/models", headers=admin)
    assert len((await client.get("/api/v1/me/models", headers=headers)).json()) == 1

    fake_cli(app).installed_names.remove("qwen3:4b")
    result = (await client.post("/api/v1/admin/models/sync", headers=admin)).json()
    assert result["unavailable"] == ["qwen3:4b"]
    assert (await client.get("/api/v1/admin/models", headers=admin)).json()[0]["status"] == "registered"
    assert (await client.get("/api/v1/me/models", headers=headers)).json() == []

    install_ollama_model(app, "qwen3:4b")
    result = (await client.post("/api/v1/admin/models/sync", headers=admin)).json()
    assert result["available"] == ["qwen3:4b"] and result["registered"] == []
    assert len((await client.get("/api/v1/me/models", headers=headers)).json()) == 1


async def test_untagged_registration_matches_installed_latest(app, client, admin):
    body = {"name": "phi4", "task": "llm", "provider": "ollama", "backend": "ollama", "source_ref": "phi4-mini"}
    assert (await client.post("/api/v1/admin/models", headers=admin, json=body)).json()["status"] == "registered"
    install_ollama_model(app, "phi4-mini:latest")
    result = (await client.post("/api/v1/admin/models/sync", headers=admin)).json()
    assert result == {"registered": [], "available": ["phi4"], "unavailable": [], "reclassified": []}
    assert [m["name"] for m in (await client.get("/api/v1/admin/models", headers=admin)).json()] == ["phi4"]


async def test_discovery_failure_does_not_break_listing(app, client, admin):
    await add_model(app, "qwen3:4b", "llm")

    async def broken():
        raise RuntimeError("ollama is down")

    fake_cli(app).installed = broken
    response = await client.get("/api/v1/admin/models", headers=admin)
    assert response.status_code == 200 and response.json()[0]["status"] == "downloaded"


async def test_non_discovering_runtimes_are_untouched(app, client, admin):
    await add_model(app, "voice", "tts", default=False)
    await client.post("/api/v1/admin/models/sync", headers=admin)
    assert (await client.get("/api/v1/admin/models", headers=admin)).json()[0]["status"] == "downloaded"


async def test_sync_is_throttled_unless_forced(app, client, admin):
    calls = []
    original = fake_cli(app).installed

    async def counting():
        calls.append(1)
        return await original()

    fake_cli(app).installed = counting
    app.state.model_sync._last_run = float("-inf")
    await app.state.model_sync.run()
    await app.state.model_sync.run()
    per_run = 2  # the chat and embedding runtimes each list what Ollama has installed
    assert len(calls) == per_run
    await app.state.model_sync.run(force=True)
    assert len(calls) == 2 * per_run


async def test_sync_endpoint_is_admin_only_and_audited(app, client, admin, staff):
    _, staff_headers = staff
    assert (await client.post("/api/v1/admin/models/sync", headers=staff_headers)).status_code == 403
    install_ollama_model(app, "qwen3:4b")
    await client.post("/api/v1/admin/models/sync", headers=admin)
    audit = await client.get("/api/v1/admin/audit", headers=admin, params={"action": "model.synced"})
    assert len(audit.json()["items"]) == 1 and audit.json()["items"][0]["details"]["registered"] == ["qwen3:4b"]


async def test_portal_sync_button_lists_new_models(app, client):
    await make_user(app, "admin@example.com", "admin")
    await client.post("/portal/login", data={"email": "admin@example.com", "password": PASSWORD})
    install_ollama_model(app, "qwen3:8b")
    headers = {"X-CSRF-Token": client.cookies["csrf_token"], "HX-Request": "true"}
    response = await client.post("/portal/models/sync", headers=headers)
    assert response.status_code == 200 and "qwen3:8b" in response.text
