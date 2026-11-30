import json

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.db.models import RequestLog
from tests.conftest import add_model, wav_bytes

OLLAMA_CHAT = "http://127.0.0.1:11434/api/chat"
DONE = {
    "message": {"role": "assistant", "content": "hi there"},
    "done": True,
    "done_reason": "stop",
    "prompt_eval_count": 5,
    "eval_count": 7,
}


@pytest.fixture
def ollama():
    with respx.mock(assert_all_called=False) as mock:
        yield mock


async def _usage(client, headers):
    return (await client.get("/api/v1/me/usage", headers=headers)).json()


async def test_openai_compatible_chat_and_usage(app, client, staff, ollama):
    _, headers = staff
    await add_model(app, "qwen3:4b", "llm")
    route = ollama.post(OLLAMA_CHAT).respond(json=DONE)
    response = await client.post(
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "qwen3:4b",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.2,
            "max_tokens": 50,
        },
    )
    body = response.json()
    assert response.status_code == 200 and body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "hi there"
    assert body["usage"] == {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}
    sent = json.loads(route.calls[0].request.content)
    assert sent["options"] == {"temperature": 0.2, "num_predict": 50} and sent["stream"] is False
    overview = await _usage(client, headers)
    assert overview["summary"]["requests"] == 1 and overview["summary"]["prompt_tokens"] == 5


async def test_openai_streaming_and_default_model(app, client, staff, ollama):
    _, headers = staff
    await add_model(app, "qwen3:4b", "llm")
    lines = [
        {"message": {"role": "assistant", "content": "he"}, "done": False},
        {"message": {"role": "assistant", "content": "llo"}, "done": False},
        {
            "message": {"role": "assistant", "content": ""},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 3,
            "eval_count": 2,
        },
    ]
    ollama.post(OLLAMA_CHAT).respond(content="\n".join(json.dumps(line) for line in lines).encode())
    async with client.stream(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={"messages": [{"role": "user", "content": "x"}], "stream": True},
    ) as response:
        text = "".join([chunk async for chunk in response.aiter_text()])
    events = [e[6:] for e in text.split("\n\n") if e.startswith("data: ")]
    assert events[-1] == "[DONE]"
    deltas = [json.loads(e)["choices"][0]["delta"].get("content", "") for e in events[:-1]]
    assert "".join(deltas) == "hello"
    async with app.state.db.session() as session:
        recorded = await session.scalar(select(RequestLog).options(undefer("*")))
    assert (recorded.input_text, recorded.output_text) == ("user: x", "hello")
    assert (await _usage(client, headers))["summary"]["completion_tokens"] == 2


async def test_custom_llm_endpoints(app, client, staff, ollama):
    _, headers = staff
    await add_model(app, "qwen3:4b", "llm")
    route = ollama.post(OLLAMA_CHAT).respond(json=DONE)
    chat = await client.post(
        "/api/v1/llm/chat", headers=headers, json={"messages": [{"role": "user", "content": "yo"}]}
    )
    assert chat.json()["message"]["content"] == "hi there" and chat.json()["usage"]["total_tokens"] == 12
    generate = await client.post("/api/v1/llm/generate", headers=headers, json={"prompt": "yo", "system": "be brief"})
    assert generate.json()["response"] == "hi there"
    sent = json.loads(route.calls[-1].request.content)["messages"]
    assert sent == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "yo"}]


async def test_upstream_failure_is_sanitized_and_logged(app, client, staff, ollama):
    _, headers = staff
    await add_model(app, "qwen3:4b", "llm")
    ollama.post(OLLAMA_CHAT).mock(side_effect=httpx.ConnectError("boom 127.0.0.1"))
    response = await client.post(
        "/v1/chat/completions", headers=headers, json={"messages": [{"role": "user", "content": "x"}]}
    )
    assert response.status_code == 502 and "127.0.0.1" not in response.text
    logs = (await client.get("/api/v1/me/logs", headers=headers)).json()["items"]
    assert logs[0]["status_code"] == 502 and logs[0]["error_code"] == "llm_upstream_error"


async def test_unavailable_model_is_rejected_and_logged(app, client, staff):
    _, headers = staff
    await add_model(app, "qwen3:4b", "llm")
    response = await client.post(
        "/v1/chat/completions", headers=headers, json={"model": "other", "messages": [{"role": "user", "content": "x"}]}
    )
    assert response.status_code == 404 and response.json()["error"]["code"] == "model_not_available"
    assert (await client.get("/api/v1/me/logs", headers=headers)).json()["items"][0][
        "error_code"
    ] == "model_not_available"


async def test_ungranted_service_is_forbidden_to_staff(app, client):
    from tests.conftest import login, make_user

    await make_user(app, "voice@example.com", grants=("tts",))
    headers = await login(client, "voice@example.com")
    await add_model(app, "qwen3:4b", "llm")
    response = await client.post(
        "/v1/chat/completions", headers=headers, json={"messages": [{"role": "user", "content": "x"}]}
    )
    assert response.status_code == 403 and response.json()["error"]["code"] == "service_not_allowed"


async def test_tts_returns_wav_and_counts_characters(app, client, staff):
    _, headers = staff
    await add_model(app, "voice", "tts")
    response = await client.post("/api/v1/tts", headers=headers, json={"text": "hello world", "speed": 1.0})
    assert response.status_code == 200 and response.headers["content-type"] == "audio/wav"
    assert response.content[:4] == b"RIFF"
    assert (await _usage(client, headers))["summary"]["characters"] == 11
    voices = await client.get("/api/v1/tts/voices", headers=headers)
    assert voices.json()["voices"] == ["af_test"]


async def test_tts_input_validation(app, client, staff):
    _, headers = staff
    await add_model(app, "voice", "tts")
    for body in ({"text": ""}, {"text": "x", "speed": 99}, {"text": "x", "voice": "../../etc"}, {"text": "x" * 6000}):
        assert (await client.post("/api/v1/tts", headers=headers, json=body)).status_code == 422


async def test_stt_transcribes_and_counts_audio_seconds(app, client, staff):
    _, headers = staff
    await add_model(app, "whisper", "stt")
    response = await client.post(
        "/api/v1/stt", headers=headers, files={"file": ("a.wav", wav_bytes(2.0), "audio/wav")}, data={"language": "en"}
    )
    body = response.json()
    assert response.status_code == 200 and body["text"] == "hello world" and body["duration_s"] == 2.0
    assert (await _usage(client, headers))["summary"]["audio_seconds"] == 2.0
    async with app.state.db.session() as session:
        recorded = await session.scalar(select(RequestLog).options(undefer("*")))
    assert recorded.input_text == "file: a.wav, task: transcribe, language: en"
    assert recorded.output_text == "hello world"


async def test_stt_rejects_bad_uploads(app, client, staff):
    _, headers = staff
    await add_model(app, "whisper", "stt")
    post = lambda **kw: client.post("/api/v1/stt", headers=headers, **kw)  # noqa: E731
    assert (await post(files={"file": ("a.exe", b"MZ", "application/octet-stream")})).status_code == 415
    assert (await post(files={"file": ("a.wav", wav_bytes(), "text/plain")})).status_code == 415
    assert (await post(files={"file": ("a.wav", b"", "audio/wav")})).status_code == 422
    assert (await post(files={"file": ("a.wav", b"not audio at all", "audio/wav")})).json()["error"][
        "code"
    ] == "invalid_audio"
    assert (
        await post(files={"file": ("a.wav", wav_bytes(), "audio/wav")}, data={"language": "../x"})
    ).status_code == 422


async def test_rate_limit_and_quota_enforced(app, client, admin, staff, ollama):
    user, headers = staff
    await add_model(app, "qwen3:4b", "llm")
    ollama.post(OLLAMA_CHAT).respond(json=DONE)

    def chat():
        return client.post(
            "/v1/chat/completions", headers=headers, json={"messages": [{"role": "user", "content": "x"}]}
        )

    await client.put(
        f"/api/v1/admin/users/{user.id}/quotas",
        headers=admin,
        json=[{"service": "llm", "unit": "tokens", "monthly_limit": 12}],
    )
    assert (await chat()).status_code == 200
    exceeded = await chat()
    assert exceeded.status_code == 429 and exceeded.json()["error"]["code"] == "quota_exceeded"
    assert (await _usage(client, headers))["quotas"][0]["remaining"] == 0

    await client.put(f"/api/v1/admin/users/{user.id}/quotas", headers=admin, json=[])
    await client.put(f"/api/v1/admin/users/{user.id}/rate-limit", headers=admin, json={"rpm": 2})
    app.state.rate_limiter = type(app.state.rate_limiter)()
    assert [(await chat()).status_code for _ in range(3)] == [200, 200, 429]


async def test_disabled_plugin_hides_its_routes(app, client, admin, staff):
    _, headers = staff
    await add_model(app, "voice", "tts")
    await client.patch("/api/v1/admin/plugins/tts", headers=admin, json={"enabled": False})
    response = await client.post("/api/v1/tts", headers=headers, json={"text": "hi"})
    assert response.status_code == 404 and response.json()["error"]["code"] == "service_disabled"
    await client.patch("/api/v1/admin/plugins/tts", headers=admin, json={"enabled": True})
    assert (await client.post("/api/v1/tts", headers=headers, json={"text": "hi"})).status_code == 200


async def _chat(client, headers, **body):
    return await client.post(
        "/v1/chat/completions", headers=headers, json={"messages": [{"role": "user", "content": "x"}], **body}
    )


async def test_unstarted_model_gets_friendly_error(app, client, staff):
    _, headers = staff
    await add_model(app, "idle:1b", "llm", started=False)
    error = (await _chat(client, headers, model="idle:1b")).json()["error"]
    assert error["code"] == "model_not_started" and "not running" in error["message"]


async def test_unknown_and_ungranted_models_get_friendly_errors(app, client):
    from tests.conftest import login, make_user

    user = await make_user(app, "one@example.com", grants=())
    async with app.state.db.session() as session:
        from app.db.models import ServiceGrant

        session.add(ServiceGrant(user_id=user.id, service="llm", all_models=False))
        await session.commit()
    headers = await login(client, "one@example.com")
    await add_model(app, "secret:7b", "llm")
    forbidden = await _chat(client, headers, model="secret:7b")
    assert forbidden.status_code == 403 and forbidden.json()["error"]["code"] == "model_not_allowed"
    missing = await _chat(client, headers, model="nope:1b")
    assert missing.status_code == 404 and "does not exist" in missing.json()["error"]["message"]
