from collections import namedtuple

import psutil
import pytest
import respx

from app.core.config import Settings
from app.modules.system.metrics import HostMetrics, escalate, level_for
from tests.conftest import add_model, install_ollama_model, login, make_user
from tests.test_analytics import _generate_traffic

BASE = "/api/v1/admin/system"


@pytest.mark.parametrize(
    ("percent", "level"), [(10, "normal"), (79.9, "normal"), (80, "warn"), (91.9, "warn"), (92, "critical")]
)
def test_level_for_thresholds(percent, level):
    assert level_for(percent, 80, 92) == level


def test_escalate_caps_at_critical():
    assert [escalate(x) for x in ("normal", "warn", "critical")] == ["warn", "critical", "critical"]


async def test_metrics_shape_and_history(app, client, admin, tmp_path):
    body = (await client.get(f"{BASE}/metrics", headers=admin)).json()
    assert 0 <= body["cpu"]["percent"] <= 100 and body["cpu"]["cores"] >= 1 and len(body["cpu"]["load_avg"]) == 3
    assert body["memory"]["total"] > 0 and body["memory"]["level"] in {"normal", "warn", "critical"}
    assert body["storage"]["volumes"] and body["storage"]["models_dir_bytes"] >= 0
    assert len((await client.get(f"{BASE}/history", headers=admin)).json()) >= 1


async def test_metrics_memory_pressure_uses_thresholds(app, monkeypatch, tmp_path):
    vm = namedtuple("vm", "total available percent")
    swap = namedtuple("swap", "total used percent")
    monkeypatch.setattr(psutil, "virtual_memory", lambda: vm(100, 10, 90.0))
    monkeypatch.setattr(psutil, "swap_memory", lambda: swap(100, 10, 10.0))
    metrics = HostMetrics(app.state.settings, tmp_path)
    assert metrics._memory().level == "warn"
    monkeypatch.setattr(psutil, "swap_memory", lambda: swap(100, 60, 60.0))
    assert metrics._memory().level == "critical"


async def test_system_endpoints_are_admin_only(client, staff):
    _, headers = staff
    for path in ("metrics", "history", "models", "model-usage"):
        assert (await client.get(f"{BASE}/{path}", headers=headers)).status_code == 403
        assert (await client.get(f"{BASE}/{path}")).status_code == 401


async def test_model_inventory_counts(app, client, admin):
    await add_model(app, "qwen3:4b", "llm")
    await add_model(app, "voice", "tts")
    await add_model(app, "gone:1b", "llm", default=False)
    app.state.plugins.loaded["llm"].instance.runtime._cli.installed_names.remove("gone:1b")
    install_ollama_model(app, "stray:7b")
    inv = (await client.get(f"{BASE}/models", headers=admin)).json()
    assert inv["registered"] == 3 and inv["downloaded"] == 3
    assert inv["unregistered"] == 1 and inv["unregistered_models"][0]["name"] == "stray:7b"
    assert {m["name"] for m in inv["models"] if not m["on_host"]} == {"gone:1b", "voice"}
    assert inv["missing_on_host"] == 2
    assert {r["task"]: r["registered"] for r in inv["by_task"]} == {"llm": 2, "tts": 1}


async def test_model_usage_counts_distinct_users(app, client, admin, staff):
    _, headers = staff
    await _generate_traffic(app, client, headers)
    await make_user(app, "other@example.com")
    other = await login(client, "other@example.com")
    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://127.0.0.1:11434/api/chat").respond(
            json={"message": {"role": "assistant", "content": "ok"}, "done": True}
        )
        await client.post("/v1/chat/completions", headers=other, json={"messages": [{"role": "user", "content": "x"}]})
    body = (await client.get(f"{BASE}/model-usage", headers=admin)).json()
    rows = {r["model_name"]: r for r in body["rows"]}
    assert rows["qwen3:4b"]["users"] == 2 and rows["qwen3:4b"]["requests"] == 3
    assert rows["voice"]["users"] == 1
    assert body["active_users"] == 2 and body["total_users"] == 3
    assert rows["qwen3:4b"]["granted_users"] == 3


async def test_settings_thresholds_default(settings: Settings):
    assert settings.memory_warn_pct < settings.memory_critical_pct
