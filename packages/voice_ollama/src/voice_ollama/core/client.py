import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from voice_ollama.core.settings import OllamaSettings


class OllamaError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class OllamaClient:
    def __init__(self, settings: OllamaSettings):
        self._http = httpx.AsyncClient(
            base_url=settings.base_url,
            timeout=httpx.Timeout(settings.request_timeout_s, connect=5),
        )

    async def version(self) -> str:
        try:
            response = await self._http.get("/api/version", timeout=5)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise OllamaError("ollama server unreachable") from exc
        return response.json()["version"]

    async def probe(self) -> tuple[str, list[dict[str, Any]], float]:
        started = time.perf_counter()
        try:
            version = await self._http.get("/api/version", timeout=5)
            version.raise_for_status()
            running = await self._http.get("/api/ps", timeout=5)
            running.raise_for_status()
        except httpx.HTTPError as exc:
            raise OllamaError(describe_failure(exc)) from exc
        latency = (time.perf_counter() - started) * 1000
        return version.json()["version"], running.json().get("models", []), latency

    async def tags(self) -> dict[str, int]:
        try:
            response = await self._http.get("/api/tags", timeout=5)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise OllamaError("ollama server unreachable") from exc
        return {m["name"]: int(m["size"]) for m in response.json().get("models", []) if "name" in m and "size" in m}

    async def capabilities(self, model: str) -> list[str]:
        try:
            response = await self._http.post("/api/show", json={"model": model}, timeout=10)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise _error(exc) from exc
        return response.json().get("capabilities", [])

    async def embed(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._http.post("/api/embed", json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise _error(exc) from exc
        return response.json()

    async def chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._http.post("/api/chat", json={**payload, "stream": False})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise _error(exc) from exc
        return response.json()

    async def stream_chat(self, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        try:
            async with self._http.stream("POST", "/api/chat", json={**payload, "stream": True}) as response:
                if response.is_error:
                    await response.aread()
                    response.raise_for_status()
                async for line in response.aiter_lines():
                    if line:
                        yield json.loads(line)
        except httpx.HTTPError as exc:
            raise _error(exc) from exc

    async def aclose(self) -> None:
        await self._http.aclose()


def _error(exc: httpx.HTTPError) -> OllamaError:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return OllamaError(f"ollama returned HTTP {status}", status)
    if isinstance(exc, httpx.TimeoutException):
        return OllamaError("ollama request timed out", 504)
    return OllamaError("ollama server unreachable")


def describe_failure(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} from {exc.request.url.path}"
    kind = {
        httpx.ConnectError: "connection refused or host unreachable (the Ollama server is not running)",
        httpx.ConnectTimeout: "timed out connecting (the Ollama server did not accept the connection)",
        httpx.ReadTimeout: "timed out waiting for a response (the Ollama server is hung or overloaded)",
        httpx.RemoteProtocolError: "connection dropped mid-response (the Ollama server stopped or crashed)",
    }
    detail = next((text for cls, text in kind.items() if isinstance(exc, cls)), "request failed")
    return f"{type(exc).__name__}: {detail}; {exc}".rstrip("; ")
