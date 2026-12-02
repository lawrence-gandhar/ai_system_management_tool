import json
import stat

import httpx
import pytest
import respx
from voice_ollama.core.cli import OllamaCLI, OllamaCLIError, parse_table
from voice_ollama.core.client import OllamaClient, OllamaError
from voice_ollama.core.runtime import OllamaRuntime
from voice_ollama.core.settings import OllamaSettings
from voice_ollama.health.checker import check_health
from voice_ollama.llm.schemas import ChatRequest, GenerateRequest, Message
from voice_ollama.llm.service import LLMService
from voice_plugin_sdk import ModelSpec, Usage, normalize_ref

LIST_OUTPUT = """NAME                ID              SIZE      MODIFIED
phi4-mini:latest    78fad5d182a7    2.5 GB    4 hours ago
qwen3:8b            500a1f067a9f    5.2 GB    4 hours ago
"""
PS_OUTPUT = """NAME        ID              SIZE      PROCESSOR    CONTEXT    RUNNER      UNTIL
qwen3:4b    359d7dd4bcda    3.2 GB    100% GPU     4096       llamacpp    29 minutes from now
"""

FAKE_OLLAMA = r"""#!/bin/sh
case "$1" in
  --version) echo "Warning: could not connect to a running Ollama instance" >&2; echo "ollama version is 9.9.9" ;;
  list) printf 'NAME  ID  SIZE  MODIFIED\nqwen3:4b  abc  2.5 GB  4 hours ago\n' ;;
  pull)
    printf 'pulling manifest\n'; printf 'pulling aaa:  10%% \xe2\x96\x95\r'; printf 'pulling aaa: 100%%\n'
    printf 'pulling bbb:  50%%\n'; echo success ;;
  run) cat > /dev/null; echo "host=$OLLAMA_HOST args=$*" > "$FAKE_LOG" ;;
  stop) echo "model not running" >&2; exit 1 ;;
  sleep) sleep 30 ;;
esac
"""


@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    script = tmp_path / "ollama"
    script.write_text(FAKE_OLLAMA)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log"))
    return script


def settings(**kw) -> OllamaSettings:
    return OllamaSettings(**kw)


def test_parse_tables():
    assert parse_table(LIST_OUTPUT)[1] == {
        "name": "qwen3:8b",
        "id": "500a1f067a9f",
        "size": "5.2 GB",
        "modified": "4 hours ago",
    }
    ps = parse_table(PS_OUTPUT)[0]
    assert ps["name"] == "qwen3:4b" and ps["until"] == "29 minutes from now" and ps["processor"] == "100% GPU"
    assert parse_table("") == [] and parse_table("NAME  ID\n") == []


def test_normalize_ref():
    assert normalize_ref("qwen3") == "qwen3:latest" and normalize_ref("qwen3:4b") == "qwen3:4b"
    assert (
        normalize_ref("hf.co/user/repo") == "hf.co/user/repo:latest"
        and normalize_ref("host:5000/m") == "host:5000/m:latest"
    )


async def test_cli_commands_against_fake_binary(fake_bin, tmp_path):
    cli = OllamaCLI(settings(bin=str(fake_bin), host="10.0.0.5:11434"))
    assert await cli.version() == "9.9.9"
    assert (await cli.installed())[0]["name"] == "qwen3:4b"
    await cli.start("qwen3:4b")
    log = (tmp_path / "log").read_text()
    assert "host=10.0.0.5:11434" in log and "run qwen3:4b --keepalive 30m" in log
    with pytest.raises(OllamaCLIError, match="model not running"):
        await cli.stop("qwen3:4b")


async def test_cli_pull_progress_is_monotonic(fake_bin):
    seen: list[float] = []
    await OllamaCLI(settings(bin=str(fake_bin))).pull("qwen3:4b", seen.append)
    assert seen == sorted(seen) and 0 < seen[-1] < 100


@pytest.mark.parametrize("bad", ["-rf", "a b", "x;y", "", "$(id)", "a\nb"])
async def test_cli_rejects_unsafe_names(fake_bin, bad):
    cli = OllamaCLI(settings(bin=str(fake_bin)))
    for call in (cli.start, cli.stop, cli.remove):
        with pytest.raises(ValueError):
            await call(bad)
    with pytest.raises(ValueError):
        await cli.pull(bad, lambda pct: None)


async def test_cli_missing_binary_and_timeout(fake_bin, tmp_path):
    with pytest.raises(OllamaCLIError, match="not found"):
        await OllamaCLI(settings(bin=str(tmp_path / "missing"))).installed()
    slow = tmp_path / "slow"
    slow.write_text("#!/bin/sh\nsleep 30\n")
    slow.chmod(0o755)
    with pytest.raises(OllamaCLIError, match="timed out"):
        await OllamaCLI(settings(bin=str(slow), cmd_timeout_s=0.3)).installed()


def spec(ref="qwen3:4b") -> ModelSpec:
    return ModelSpec(id=1, name="m", task="llm", provider="ollama", backend="ollama", source_ref=ref)


class FakeCLI:
    async def installed(self):
        return [{"name": "qwen3:4b"}]

    async def running(self):
        return [{"name": "qwen3:4b"}]


async def test_runtime_matches_refs():
    runtime = OllamaRuntime(FakeCLI())
    assert await runtime.installed(spec()) and await runtime.installed(spec("qwen3:4b"))
    assert not await runtime.installed(spec("other"))
    assert await runtime.loaded_ids([spec(), spec("qwen3:8b")]) == {1}


CHAT_DONE = {
    "message": {"role": "assistant", "content": "ok"},
    "done": True,
    "done_reason": "length",
    "prompt_eval_count": 3,
    "eval_count": 9,
}


@respx.mock
async def test_llm_service_maps_options_and_usage():
    route = respx.post("http://127.0.0.1:11434/api/chat").respond(json=CHAT_DONE)
    service = LLMService(OllamaClient(settings()), settings())
    request = ChatRequest(
        messages=[Message(role="user", content="hi")], temperature=0.1, top_p=0.9, max_tokens=5, stop=["x"]
    )
    usage = Usage()
    result = await service.chat(spec(), request, usage)
    assert (result.text, result.finish_reason) == ("ok", "length") and (
        usage.prompt_tokens,
        usage.completion_tokens,
    ) == (3, 9)
    sent = json.loads(route.calls[0].request.content)
    assert (
        sent["options"] == {"temperature": 0.1, "top_p": 0.9, "num_predict": 5, "stop": ["x"]}
        and sent["model"] == "qwen3:4b"
    )


@respx.mock
async def test_llm_service_streams_deltas_and_final_usage():
    lines = [{"message": {"content": "a"}, "done": False}, {"message": {"content": "b"}, "done": False}, CHAT_DONE]
    respx.post("http://127.0.0.1:11434/api/chat").respond(content="\n".join(map(json.dumps, lines)).encode())
    usage = Usage()
    events = [
        e
        async for e in LLMService(OllamaClient(settings()), settings()).stream(
            spec(), ChatRequest(messages=[Message(role="user", content="hi")]), usage
        )
    ]
    assert events == [("a", None), ("b", None), ("", "length")] and usage.completion_tokens == 9


@respx.mock
async def test_llm_service_streams_throttled_thinking_heartbeats_without_leaking_text():
    think = {"message": {"content": "", "thinking": "secret reasoning"}, "done": False}
    lines = [think, think, {"message": {"content": "a"}, "done": False}, CHAT_DONE]
    respx.post("http://127.0.0.1:11434/api/chat").respond(content="\n".join(map(json.dumps, lines)).encode())
    events = [
        e
        async for e in LLMService(OllamaClient(settings()), settings()).stream(
            spec(), ChatRequest(messages=[Message(role="user", content="hi")]), Usage()
        )
    ]
    assert events == [("", None), ("a", None), ("", "length")]


@respx.mock
async def test_client_errors_do_not_leak_details():
    respx.post("http://127.0.0.1:11434/api/chat").mock(side_effect=httpx.ConnectError("secret-host"))
    with pytest.raises(OllamaError) as excinfo:
        await OllamaClient(settings()).chat({"model": "x", "messages": []})
    assert "secret-host" not in str(excinfo.value)
    respx.post("http://127.0.0.1:11434/api/chat").respond(500, text="stack trace here")
    with pytest.raises(OllamaError) as excinfo:
        await OllamaClient(settings()).chat({"model": "x", "messages": []})
    assert "stack trace" not in str(excinfo.value) and "500" in str(excinfo.value)


def test_generate_request_becomes_chat():
    chat = GenerateRequest(prompt="p", system="s", temperature=0.3, model="m").as_chat()
    assert [m.role for m in chat.messages] == ["system", "user"] and chat.temperature == 0.3 and chat.model == "m"


def test_request_limits():
    for bad in (
        {"messages": []},
        {"messages": [{"role": "root", "content": "x"}]},
        {"messages": [{"role": "user", "content": "x"}], "temperature": 5},
    ):
        with pytest.raises(ValueError):
            ChatRequest(**bad)


@respx.mock
async def test_health_reports_unreachable_and_missing_cli(fake_bin, tmp_path):
    respx.get("http://127.0.0.1:11434/api/version").mock(side_effect=httpx.ConnectError("down"))
    down = await check_health(
        settings(bin=str(fake_bin)), OllamaCLI(settings(bin=str(fake_bin))), OllamaClient(settings())
    )
    assert down.cli_found and not down.server_reachable and down.cli_version == "9.9.9" and down.error
    missing = settings(bin=str(tmp_path / "nope"))
    report = await check_health(missing, OllamaCLI(missing), OllamaClient(missing))
    assert not report.cli_found and report.error == "ollama binary not found"


@respx.mock
async def test_health_reports_models_when_reachable(fake_bin):
    respx.get("http://127.0.0.1:11434/api/version").respond(json={"version": "9.9.9"})
    cfg = settings(bin=str(fake_bin))
    report = await check_health(cfg, OllamaCLI(cfg), OllamaClient(cfg))
    assert report.server_reachable and report.latency_ms is not None and report.installed[0]["name"] == "qwen3:4b"


async def test_runtime_discovers_installed_models():
    class Cli:
        async def installed(self):
            return [{"name": "qwen3:8b"}, {"name": "phi4-mini:latest"}]

    runtime = OllamaRuntime(Cli())
    found = await runtime.discover()
    assert [(m.name, m.source_ref, m.backend) for m in found] == [
        ("phi4-mini:latest", "phi4-mini:latest", "ollama"),
        ("qwen3:8b", "qwen3:8b", "ollama"),
    ]
    assert runtime.discovery_provider == "ollama"
    assert runtime.canonical_ref("phi4-mini") == "phi4-mini:latest"


@respx.mock
async def test_structured_output_sets_format_and_disables_thinking():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    respx.post("http://127.0.0.1:11434/api/show").respond(json={"capabilities": ["completion", "thinking"]})
    route = respx.post("http://127.0.0.1:11434/api/chat").respond(json=CHAT_DONE)
    service = LLMService(OllamaClient(settings()), settings())
    request = ChatRequest(
        messages=[Message(role="user", content="hi")],
        response_format={"type": "json_schema", "json_schema": {"name": "x", "schema": schema}},
    )
    await service.chat(spec(), request, Usage())
    sent = json.loads(route.calls[0].request.content)
    assert sent["format"] == schema and sent["think"] is False
    plain = ChatRequest(messages=[Message(role="user", content="hi")])
    await service.chat(spec(), plain, Usage())
    assert "format" not in json.loads(route.calls[1].request.content)
    assert "think" not in json.loads(route.calls[1].request.content)
    explicit = ChatRequest(messages=[Message(role="user", content="hi")], think=True, response_format={"type": "json_object"})
    await service.chat(spec(), explicit, Usage())
    sent = json.loads(route.calls[2].request.content)
    assert sent["format"] == "json" and sent["think"] is True


@respx.mock
async def test_timeout_maps_to_504():
    respx.post("http://127.0.0.1:11434/api/chat").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(OllamaError) as excinfo:
        await OllamaClient(settings()).chat({"model": "x", "messages": []})
    assert excinfo.value.status_code == 504
