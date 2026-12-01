# Usage and analytics (`app/modules/usage`)

Every service call is authorized, metered and logged through `ServiceContext` (see [plug-ins](../plugins.md)).

## Enforcement order

1. API key scope (`service_not_in_key_scope`, 403)
2. Rate limit per user, sliding one-minute window (`rate_limited`, 429, `Retry-After`)
3. Runtime reachable (`runtime_offline`, 503; see [Ollama monitoring](system.md#ollama-monitoring))
4. Grants, model availability and defaults (`model_not_available`, `no_default_model`, 404), then the model must be started (`model_not_started`, 409)
5. Monthly quota (`quota_exceeded`, 429)

The rate limiter is in memory (single worker). Quota checks read the counter before the call, so concurrent requests can overshoot slightly.

## Recorded

`request_logs` (one row per call, including denials and failures): user, key, auth type, service, endpoint, model, status, error code, latency, tokens, characters, audio seconds, IP, user agent, input text and output text. `usage_counters` holds monthly totals used for quotas. Streaming calls are recorded when the stream ends.

| Service | Input text | Output text |
| --- | --- | --- |
| LLM | Every message sent, with its role | Reply (partial if the stream was cut) |
| Embeddings | Every input text | None (vectors are not stored) |
| TTS | Text to speak | None (audio is not stored) |
| STT | File name, task, language (audio is not stored) | Transcript |

Secrets matching the [logging](logging.md) redaction patterns are masked. Requests denied by `authorize` or rejected by schema validation have no text. Only admins can read content, in the portal (Analytics → Activity log → Details) or through `GET .../logs/{id}`.

## Endpoints

| Endpoint | Description |
| --- | --- |
| `GET /api/v1/me/usage` | Own summary, time series and quota status |
| `GET /api/v1/me/quotas`, `/me/logs` | Own quotas / paged logs |
| `GET /api/v1/admin/analytics/summary` | Totals, errors, tokens, characters, audio seconds, latency |
| `GET .../timeseries?bucket=hour\|day` | Time series |
| `GET .../top?by=user\|model\|service` | Consumption ranking |
| `GET .../logs` | Paged logs with user email and API key name |
| `GET .../logs/{id}` | One entry with its input and output text |
| `GET .../usage-by-user` | Total time, requests, errors, first and last use per user and service |

Admin filters: `user_id`, `service`, `model`, `start`, `end` (default: last 30 days), plus `status_class=ok|error` on logs. Staff endpoints are always scoped to the caller. Logs and their content are not pruned automatically.
