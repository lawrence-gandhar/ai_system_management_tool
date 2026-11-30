import json

import respx

from tests.conftest import add_model, create_api_key, login, make_user, wav_bytes

DONE = {"message": {"role": "assistant", "content": "ok"}, "done": True, "prompt_eval_count": 4, "eval_count": 6}


async def _generate_traffic(app, client, headers):
    await add_model(app, "qwen3:4b", "llm")
    await add_model(app, "voice", "tts")
    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://127.0.0.1:11434/api/chat").respond(json=DONE)
        for _ in range(2):
            await client.post(
                "/v1/chat/completions", headers=headers, json={"messages": [{"role": "user", "content": "x"}]}
            )
    await client.post("/api/v1/tts", headers=headers, json={"text": "hello"})
    await client.post(
        "/v1/chat/completions", headers=headers, json={"model": "nope", "messages": [{"role": "user", "content": "x"}]}
    )


async def test_admin_analytics_aggregations(app, client, admin, staff):
    _, headers = staff
    await _generate_traffic(app, client, headers)
    summary = (await client.get("/api/v1/admin/analytics/summary", headers=admin)).json()
    assert summary["requests"] == 4 and summary["errors"] == 1
    assert summary["prompt_tokens"] == 8 and summary["completion_tokens"] == 12 and summary["characters"] == 5
    only_llm = (await client.get("/api/v1/admin/analytics/summary", headers=admin, params={"service": "llm"})).json()
    assert only_llm["requests"] == 3
    series = (await client.get("/api/v1/admin/analytics/timeseries", headers=admin, params={"bucket": "hour"})).json()
    assert sum(p["requests"] for p in series) == 4
    top_users = (await client.get("/api/v1/admin/analytics/top", headers=admin, params={"by": "user"})).json()
    assert top_users[0]["label"] == "staff@example.com" and top_users[0]["requests"] == 4
    top_models = (await client.get("/api/v1/admin/analytics/top", headers=admin, params={"by": "model"})).json()
    assert {r["label"]: r["requests"] for r in top_models}["qwen3:4b"] == 2
    errors = (await client.get("/api/v1/admin/analytics/logs", headers=admin, params={"status_class": "error"})).json()
    assert errors["total"] == 1 and errors["items"][0]["error_code"] == "model_not_available"


async def test_logs_are_filterable_and_paginated(app, client, admin, staff):
    user, headers = staff
    await _generate_traffic(app, client, headers)
    page = (
        await client.get("/api/v1/admin/analytics/logs", headers=admin, params={"user_id": str(user.id), "size": 2})
    ).json()
    assert page["total"] == 4 and len(page["items"]) == 2
    other = (
        await client.get(
            "/api/v1/admin/analytics/logs", headers=admin, params={"user_id": "00000000-0000-0000-0000-000000000000"}
        )
    ).json()
    assert other["total"] == 0


async def test_staff_only_see_their_own_usage(app, client, staff):
    _, headers = staff
    await _generate_traffic(app, client, headers)
    await make_user(app, "other@example.com")
    other = await login(client, "other@example.com")
    mine = (await client.get("/api/v1/me/usage", headers=headers)).json()
    theirs = (await client.get("/api/v1/me/usage", headers=other)).json()
    assert mine["summary"]["requests"] == 4 and theirs["summary"]["requests"] == 0
    assert (await client.get("/api/v1/me/logs", headers=other)).json()["total"] == 0


async def test_api_key_requests_are_attributed_to_the_key(app, client, staff, admin):
    _, headers = staff
    await add_model(app, "qwen3:4b", "llm")
    key = (await create_api_key(client, headers, app, "llm")).json()
    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://127.0.0.1:11434/api/chat").respond(json=DONE)
        await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key['key']}"},
            json={"messages": [{"role": "user", "content": "x"}]},
        )
    entry = (await client.get("/api/v1/admin/analytics/logs", headers=admin)).json()["items"][0]
    assert entry["auth_type"] == "api_key" and entry["api_key_id"] == key["id"]
    assert json.dumps(entry).find(key["key"]) == -1


async def test_activity_log_shows_who_used_what_for_how_long(app, client, staff, admin):
    user, headers = staff
    await _generate_traffic(app, client, headers)
    items = (await client.get("/api/v1/admin/analytics/logs", headers=admin)).json()["items"]
    assert {i["user_email"] for i in items} == {"staff@example.com"} and "input_text" not in items[0]
    usage = (await client.get("/api/v1/admin/analytics/usage-by-user", headers=admin)).json()
    by_service = {row["service"]: row for row in usage}
    assert by_service["llm"]["requests"] == 3 and by_service["llm"]["errors"] == 1
    assert by_service["tts"]["user_id"] == str(user.id) and by_service["tts"]["total_ms"] >= 0
    assert by_service["llm"]["first_used"] <= by_service["llm"]["last_used"]
    details = {}
    for item in items:
        if item["status_code"] == 200:
            found = await client.get(f"/api/v1/admin/analytics/logs/{item['id']}", headers=admin)
            details[item["service"]] = found.json()
    assert details["llm"]["input_text"] == "user: x" and details["llm"]["output_text"] == "ok"
    assert details["tts"]["input_text"] == "hello" and details["tts"]["output_text"] is None
    missing = await client.get("/api/v1/admin/analytics/logs/999999", headers=admin)
    assert missing.status_code == 404
    page = await client.get(f"/portal/analytics/logs/{details['llm']['id']}", headers=admin)
    assert "user: x" in page.text


async def test_content_is_admin_only(app, client, staff):
    _, headers = staff
    await _generate_traffic(app, client, headers)
    entry = (await client.get("/api/v1/me/logs", headers=headers)).json()["items"][0]
    assert "input_text" not in entry
    for path in (f"/api/v1/admin/analytics/logs/{entry['id']}", f"/portal/analytics/logs/{entry['id']}"):
        assert (await client.get(path, headers=headers)).status_code == 403
    assert (await client.get("/api/v1/admin/analytics/usage-by-user", headers=headers)).status_code == 403


async def test_content_is_sanitized_before_storage(app, client, staff, admin):
    _, headers = staff
    await add_model(app, "voice", "tts")
    secret = "vk_abc123_supersecretvalue"
    text = f"say\x00 {secret} <script>"
    assert (await client.post("/api/v1/tts", headers=headers, json={"text": text})).status_code == 200
    entry = (await client.get("/api/v1/admin/analytics/logs", headers=admin)).json()["items"][0]
    detail = (await client.get(f"/api/v1/admin/analytics/logs/{entry['id']}", headers=admin)).json()
    assert detail["input_text"] == "say vk_abc123_[redacted] <script>"
    page = await client.get(f"/portal/analytics/logs/{entry['id']}", headers=admin)
    assert "&lt;script&gt;" in page.text and "<script>" not in page.text


async def test_rejected_uploads_and_long_text_are_logged(app, client, staff):
    _, headers = staff
    await add_model(app, "whisper", "stt")
    await add_model(app, "voice", "tts")
    await client.post("/api/v1/stt", headers=headers, files={"file": ("a.wav", b"nope", "audio/wav")})
    await client.post("/api/v1/tts", headers=headers, json={"text": "x" * 6000})
    items = (await client.get("/api/v1/me/logs", headers=headers)).json()["items"]
    assert [i["error_code"] for i in items] == ["text_too_long", "invalid_audio"]
    assert items[1]["audio_seconds"] == 0 and items[0]["characters"] == 0


async def test_stt_usage_logged_on_failure(app, client, staff):
    _, headers = staff
    await add_model(app, "whisper", "stt")

    async def explode(*args, **kwargs):
        raise RuntimeError("secret internal detail")

    app.state.plugins.loaded["stt"].instance.runtime.transcribe = explode
    response = await client.post("/api/v1/stt", headers=headers, files={"file": ("a.wav", wav_bytes(), "audio/wav")})
    assert response.status_code == 500 and "secret internal detail" not in response.text
    entry = (await client.get("/api/v1/me/logs", headers=headers)).json()["items"][0]
    assert entry["status_code"] == 500 and entry["error_code"] == "stt_failed"
