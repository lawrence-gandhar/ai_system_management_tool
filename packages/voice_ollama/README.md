# voice-ollama

Three plug-ins over a shared Ollama core. Ollama runs on the host; models are managed with the `ollama` CLI and used over HTTP.

| Plug-in | Routes |
| --- | --- |
| `ollama_health` (admin only) | `GET /api/v1/ollama/health` — CLI found and version, server reachability and latency, installed and running models; `503` when the server is down |
| `llm` | `POST /api/v1/llm/chat`, `POST /api/v1/llm/generate`, `POST /v1/chat/completions`, `GET /v1/models`; chat, generate and completions support `stream` (SSE) |
| `embed` | `POST /api/v1/embed`, `POST /v1/embeddings` (see [Models](../../docs/modules/models.md#embeddings)) |

## Core

- `core/cli.py` `OllamaCLI`: `pull` (with progress), `start` (`run --keepalive`), `stop`, `remove`, `installed`, `running`, `version`. Argument lists only, validated model names, stdin closed, timeouts, `OLLAMA_HOST` set per call.
- `core/client.py` `OllamaClient`: async HTTP for version, installed sizes, model capabilities, embeddings, chat and streaming chat. Errors are generic (no upstream details leak).
- `core/runtime.py` `OllamaRuntime`: adapts the CLI to the SDK `ModelRuntime` and reports installed models for automatic registration (`discover`). `OllamaEmbeddingRuntime` serves the embedding-only models and loads them through the HTTP API.
- `llm/service.py` `LLMService`: maps requests to Ollama options (`temperature`, `top_p`, `max_tokens`, `stop`) and reads token usage.
- `embed/service.py` `EmbeddingService`: sends embedding requests and records token usage.

Only final message content is returned; a reasoning model's separate "thinking" output is not forwarded.

## Config (env)

`OLLAMA_HOST` (default `127.0.0.1:11434`), `OLLAMA_BIN`, `OLLAMA_CMD_TIMEOUT_S`, `OLLAMA_PULL_TIMEOUT_S`, `OLLAMA_REQUEST_TIMEOUT_S`, `OLLAMA_KEEP_ALIVE`.

```bash
pytest packages/voice_ollama
```
