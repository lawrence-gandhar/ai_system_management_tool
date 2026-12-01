from datetime import timedelta

from voice_plugin_sdk import LoadedModelInfo, RuntimeProbe

from app.core.types import utcnow
from app.logstore.query import LogFilter
from app.logstore.sections import Kind
from app.runtime.monitor import RuntimeMonitor
from app.runtime.registry import Runtimes
from tests.conftest import add_model, make_user


class ScriptedRuntime:
    discovery_provider = None

    def __init__(self):
        self.next = RuntimeProbe(online=True, version="0.1")

    async def probe(self):
        return self.next


def loaded(name="qwen3:4b", *, forever=False, expires_in=1800, size=2 * 2**30):
    return LoadedModelInfo(
        name=name,
        size_bytes=size,
        vram_bytes=size,
        context_length=4096,
        expires_at=utcnow() + timedelta(seconds=expires_in),
        keep_forever=forever,
    )


def offline(error="ConnectError: connection refused"):
    return RuntimeProbe(online=False, error=error)


async def events(app, prefix="ollama."):
    flt = LogFilter.build(kinds=[Kind.AUDIT], action=f"{prefix}*")
    page = await app.state.logs.search(flt, limit=200, project=lambda _, entry: entry)
    return [(e["action"], e["details"]) for e in reversed(page.items)]


def make_monitor(app, runtime):
    app.state.settings.runtime_monitor_interval_s = 10
    return RuntimeMonitor(
        app.state.db.sessionmaker, Runtimes({"llm": runtime}), app.state.host_metrics, app.state.settings, app.state.logs
    )


async def test_outage_is_declared_after_threshold_and_recovery_reports_downtime(app):
    runtime = ScriptedRuntime()
    monitor = make_monitor(app, runtime)
    await monitor.poll_once()
    runtime.next = offline()
    await monitor.poll_once()
    assert not monitor.is_offline("llm")
    await monitor.poll_once()
    assert monitor.is_offline("llm")
    await monitor.poll_once()
    runtime.next = RuntimeProbe(online=True, version="0.1")
    await monitor.poll_once()
    assert not monitor.is_offline("llm")
    assert [a for a, _ in await events(app)] == [
        "ollama.monitor_started",
        "ollama.online",
        "ollama.connectivity_failed",
        "ollama.offline",
        "ollama.online",
    ]
    by_action = dict(await events(app))
    recovered = [d for a, d in await events(app) if a == "ollama.online"][-1]
    assert recovered["offline_seconds"] >= 0 and recovered["failed_checks"] == 3
    assert "was offline for" in recovered["description"] and "connection refused" in recovered["description"]
    down = by_action["ollama.offline"]
    assert "OFFLINE" in down["description"] and down["error"].startswith("ConnectError")
    assert "memory" in down and down["memory"]["total_bytes"] > 0


async def test_offline_event_lists_lost_models_and_idle_time(app):
    runtime = ScriptedRuntime()
    runtime.next = RuntimeProbe(online=True, version="0.1", loaded=(loaded(),))
    monitor = make_monitor(app, runtime)
    await monitor.poll_once()
    runtime.next = offline()
    await monitor.poll_once()
    await monitor.poll_once()
    down = dict(await events(app))["ollama.offline"]
    assert [m["name"] for m in down["models_lost"]] == ["qwen3:4b"]
    assert down["idle_seconds_before_outage"] is not None
    assert monitor.status("llm")["models"] == []


async def test_model_load_and_unload_reasons(app):
    runtime = ScriptedRuntime()
    monitor = make_monitor(app, runtime)
    runtime.next = RuntimeProbe(online=True, loaded=(loaded("a:1b", expires_in=-1), loaded("b:1b", forever=True)))
    await monitor.poll_once()
    runtime.next = RuntimeProbe(online=True, loaded=())
    await monitor.poll_once()
    reasons = {d["model"]: d["reason"] for a, d in await events(app) if a == "ollama.model_unloaded"}
    assert reasons == {"a:1b": "keep_alive_expired", "b:1b": "stopped"}
    loads = [d for a, d in await events(app) if a == "ollama.model_loaded"]
    assert {d["model"] for d in loads} == {"a:1b", "b:1b"} and any(d["keep_forever"] for d in loads)


async def test_eviction_reason_when_another_model_arrives(app):
    runtime = ScriptedRuntime()
    monitor = make_monitor(app, runtime)
    runtime.next = RuntimeProbe(online=True, loaded=(loaded("big:8b", forever=True),))
    await monitor.poll_once()
    runtime.next = RuntimeProbe(online=True, loaded=(loaded("small:1b", forever=True),))
    await monitor.poll_once()
    unloaded = [d for a, d in await events(app) if a == "ollama.model_unloaded"][0]
    assert unloaded["reason"] == "evicted_for_another_model"


async def test_idle_event_after_threshold(app):
    runtime = ScriptedRuntime()
    app.state.settings.runtime_idle_threshold_s = 30
    monitor = make_monitor(app, runtime)
    runtime.next = RuntimeProbe(online=True, loaded=(loaded(forever=True),))
    await monitor.poll_once()
    state = monitor.state("llm")
    state.loaded["qwen3:4b"].first_seen = utcnow() - timedelta(seconds=120)
    await monitor.poll_once()
    idle = [d for a, d in await events(app) if a == "ollama.idle"]
    assert idle and idle[0]["idle_seconds"] >= 120
    status = monitor.status("llm")
    assert status["idle_seconds"] >= 120 and status["models"][0]["keep_forever"]


async def test_api_rejects_requests_with_friendly_message_while_offline(app, client, staff):
    _, headers = staff
    await add_model(app, "qwen3:4b", "llm")
    runtime = ScriptedRuntime()
    runtime.next = offline()
    app.state.monitor = make_monitor(app, runtime)
    await app.state.monitor.poll_once()
    await app.state.monitor.poll_once()
    response = await client.post(
        "/v1/chat/completions", headers=headers, json={"messages": [{"role": "user", "content": "x"}]}
    )
    assert response.status_code == 503 and response.json()["error"]["code"] == "runtime_offline"
    assert "administrators have been notified" in response.json()["error"]["message"]


async def test_portal_shows_offline_notice_to_staff_and_detail_to_admin(app, client):
    runtime = ScriptedRuntime()
    runtime.next = offline("ConnectError: refused")
    app.state.monitor = make_monitor(app, runtime)
    await app.state.monitor.poll_once()
    await app.state.monitor.poll_once()
    await make_user(app, "admin2@example.com", "admin")
    await make_user(app, "staff2@example.com")
    for email, expect_detail in (("staff2@example.com", False), ("admin2@example.com", True)):
        await client.post("/portal/login", data={"email": email, "password": "Passw0rd-long!"}, follow_redirects=False)
        page = await client.get("/portal/alerts")
        assert "LLM service is offline" in page.text
        assert ("ConnectError: refused" in page.text) is expect_detail
        client.cookies.clear()
