# System module

Admin-only host and model analytics. Code: `app/modules/system/`; portal page: `/portal/system`.

## Endpoints (`/api/v1/admin/system`)
| Path | Returns |
| --- | --- |
| `GET /metrics` | CPU (overall, per core, load), memory and swap with a pressure level, volume usage, bytes under `MODELS_DIR` |
| `GET /history` | In-process samples (last 120) of CPU, memory and swap percent |
| `GET /models` | Registered, downloaded, downloading, failed, unregistered, missing-on-host and loaded counts, per-service breakdown, size on host |
| `GET /model-usage?days=` | Per model: distinct users, granted users, requests, tokens, error rate; plus active and total users |

## Definitions
- **Registered**: a row in `ai_models`.
- **Unregistered**: found on the host by a discovering runtime (`ollama list`) with no registry row. Computed read-only; it does not run `ModelSync`.
- **Missing on host**: status `downloaded` in the registry, but not found on the host.
- **Users**: distinct `request_logs.user_id` in the window. **Granted**: users with an all-models service grant for the task, or an explicit model grant (soft-deleted users excluded).

## Memory pressure
`level` is `warn` or `critical` from `MEMORY_WARN_PCT` / `MEMORY_CRITICAL_PCT` (defaults 80 / 92) applied to non-reclaimable memory use. Swap use of 50% or more raises the level one step. Disk levels use `DISK_WARN_PCT` / `DISK_CRITICAL_PCT` (80 / 90).

## Notes
- History is sampled when the page or API is polled (2s cache) and is lost on restart. It is per process, so run a single worker.
- `MODELS_DIR` size is cached for 60s.
- Migration `0003` adds `ix_request_logs_model_ts` for the adoption query.
