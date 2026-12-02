# API keys (`app/modules/api_keys`)

Keys let standalone projects call the services without a portal session.

| Endpoint | Role | Description |
| --- | --- | --- |
| `GET/POST /api/v1/me/api-keys` | any | List / create own keys |
| `DELETE /api/v1/me/api-keys/{id}` | any | Revoke own key |
| `DELETE /api/v1/me/api-keys/{id}/permanent` | any | Delete own revoked key's entry (`409 api_key_not_revoked` otherwise) |
| `GET /api/v1/admin/users/{id}/api-keys` | admin | List a user's keys |
| `DELETE /api/v1/admin/api-keys/{id}` | admin | Revoke any key |
| `DELETE /api/v1/admin/api-keys/{id}/permanent` | admin | Delete any revoked key's entry |

Create body: `{name, service: "llm"|"tts"|"stt"|"embed", model_ids: [int, ...], expires_at?}`. Each key belongs to exactly one service, so a project that needs LLM and TTS holds two keys. `model_ids` must be registered, downloaded and currently started (loaded) models of that service that the owner may use; otherwise `409 model_not_started` or `404 model_not_available`. The key can only call those models (other names return `404 model_not_available`); a request that names no model uses the default if the key allows it, or the key's only model. `GET /api/v1/me/models?started=true` lists what can be selected. The full key (`vk_<prefix>_<secret>`) is returned once.

## Behaviour

- A key's services must be a subset of the owner's grants (admins: any) and are checked again on every call, so removing a grant takes effect immediately. A user may hold 25 active keys.
- Only an HMAC-SHA256 of the key (keyed with `API_KEY_PEPPER`) is stored. Verification is constant-time. Changing the pepper invalidates all keys.
- Revoked, expired or inactive-owner keys return 401. Failed attempts are audited and throttled per IP.
- Usage and logs record the key id. Deleting a revoked key removes its entry from the list and audits `api_key.deleted`; its request logs are kept without the key link.

```bash
curl http://127.0.0.1:8000/v1/chat/completions -H "Authorization: Bearer vk_..." \
  -H "Content-Type: application/json" -d '{"messages":[{"role":"user","content":"hello"}]}'
```

Keys created before this change keep their service list and are unrestricted (`restricted: false`) until revoked. Selected models stay on the key after they stop; the key works again once the model is started. Deleting a model removes it from the key.
