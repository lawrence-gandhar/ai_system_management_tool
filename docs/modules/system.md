# System module

Admin-only host analytics, model analytics and Ollama monitoring. Code: `app/modules/system/`, `app/runtime/monitor.py`; portal pages: `/portal/system`, `/portal/ollama`.

## Endpoints (`/api/v1/admin/system`)
| Path | Returns |
| --- | --- |
| `GET /metrics` | CPU (overall, per core, load), memory and swap with a pressure level, volume usage, bytes under `MODELS_DIR` |
| `GET /history` | In-process samples (last 120) of CPU, memory and swap percent |
| `GET /models` | Registered, downloaded, downloading, failed, unregistered, missing-on-host and loaded counts, per-service breakdown, size on host |
| `GET /model-usage?days=` | Per model: distinct users, granted users, requests, tokens, error rate; plus active and total users |
| `GET /ollama` | Current state of the Ollama server: online or offline, version, latency, idle time, server process, loaded models |
| `GET /ollama/history` | Memory, swap and model size samples, one per minute for up to 24 hours |

## Definitions
- **Registered**: a row in `ai_models`.
- **Unregistered**: found on the host by a discovering runtime (`ollama list`) with no registry row. Computed read-only; it does not run `ModelSync`.
- **Missing on host**: status `downloaded` in the registry, but not found on the host.
- **Users**: distinct `request_logs.user_id` in the window. **Granted**: users with an all-models service grant for the task, or an explicit model grant (soft-deleted users excluded).

## Memory pressure
`level` is `warn` or `critical` from `MEMORY_WARN_PCT` / `MEMORY_CRITICAL_PCT` (defaults 80 / 92) applied to non-reclaimable memory use. Swap use of 50% or more raises the level one step. Disk levels use `DISK_WARN_PCT` / `DISK_CRITICAL_PCT` (80 / 90).

## Ollama monitoring

A background task checks the server every `RUNTIME_MONITOR_INTERVAL_S` (10) seconds through the chat runtime. After `RUNTIME_OFFLINE_AFTER` (2) consecutive failures Ollama is declared offline: LLM requests return `503 runtime_offline` and the portal shows an alert until it is reachable again. Embedding requests are not blocked this way; they fail with `502 embedding_upstream_error`.

Connectivity failures, outages, restarts, model loads and unloads, idle periods (`RUNTIME_IDLE_THRESHOLD_S`, 600, with models loaded) and memory level changes are written as `ollama.*` [audit entries](audit.md). Use of either LLM or embedding models counts as activity. `RUNTIME_MONITOR_ENABLED=false` turns monitoring off. The history is lost on restart; the events remain in the logs.

## Notes
- History is sampled when the page or API is polled (2s cache) and is lost on restart. It is per process, so run a single worker.
- `MODELS_DIR` size is cached for 60s.
- Migration `0003` adds `ix_request_logs_model_ts` for the adoption query.
