import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from voice_plugin_sdk import ModelSpec, Usage

from voice_ollama.core.client import OllamaClient
from voice_ollama.core.settings import OllamaSettings
from voice_ollama.llm.schemas import ChatRequest

_FINISH = {"length": "length"}
THINKING_INTERVAL_S = 0.5


@dataclass
class ChatResult:
    text: str
    finish_reason: str


def _finish(record: dict[str, Any]) -> str:
    return _FINISH.get(record.get("done_reason", "stop"), "stop")


def _record_input(usage: Usage, request: ChatRequest) -> None:
    usage.input_text = "\n\n".join(f"{m.role}: {m.content}" for m in request.messages)


def _record_usage(usage: Usage, record: dict[str, Any]) -> None:
    usage.prompt_tokens = record.get("prompt_eval_count", 0)
    usage.completion_tokens = record.get("eval_count", 0)


class LLMService:
    def __init__(self, client: OllamaClient, settings: OllamaSettings):
        self._client = client
        self._settings = settings
        self._thinking: dict[str, bool] = {}

    async def _supports_thinking(self, model: str) -> bool:
        if model not in self._thinking:
            self._thinking[model] = "thinking" in await self._client.capabilities(model)
        return self._thinking[model]

    async def _think(self, spec: ModelSpec, request: ChatRequest, structured: bool) -> bool | None:
        if request.think is not None:
            return request.think
        return False if structured and await self._supports_thinking(spec.source_ref) else None

    async def _payload(self, spec: ModelSpec, request: ChatRequest) -> dict[str, Any]:
        options = {
            "temperature": request.temperature,
            "top_p": request.top_p,
            "num_predict": request.max_tokens,
            "stop": request.stop,
        }
        fmt = request.response_format.ollama_format() if request.response_format else None
        payload = {
            "model": spec.source_ref,
            "messages": [m.model_dump() for m in request.messages],
            "options": {k: v for k, v in options.items() if v is not None},
            "keep_alive": self._settings.keep_alive,
            "format": fmt,
            "think": await self._think(spec, request, fmt is not None),
        }
        return {k: v for k, v in payload.items() if v is not None}

    async def chat(self, spec: ModelSpec, request: ChatRequest, usage: Usage) -> ChatResult:
        _record_input(usage, request)
        record = await self._client.chat(await self._payload(spec, request))
        _record_usage(usage, record)
        text = record["message"]["content"]
        usage.output.append(text)
        return ChatResult(text, _finish(record))

    async def stream(
        self, spec: ModelSpec, request: ChatRequest, usage: Usage
    ) -> AsyncIterator[tuple[str, str | None]]:
        """Yields (delta, finish). An empty delta with no finish is a throttled 'still thinking' heartbeat."""
        _record_input(usage, request)
        last_beat = float("-inf")
        async for record in self._client.stream_chat(await self._payload(spec, request)):
            message = record.get("message", {})
            if record.get("done"):
                _record_usage(usage, record)
                yield "", _finish(record)
            elif delta := message.get("content"):
                usage.output.append(delta)
                yield delta, None
            elif message.get("thinking") and (now := time.monotonic()) - last_beat >= THINKING_INTERVAL_S:
                last_beat = now
                yield "", None
