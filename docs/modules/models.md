# Models (`app/modules/models`, `app/runtime`)

Registry of the models available on the host. Only admins register, download, start, stop, remove or choose defaults. Staff see only the downloaded models they are granted (`GET /api/v1/me/models`).

| Endpoint | Description |
| --- | --- |
| `GET/POST /api/v1/admin/models` | List with loaded state / register |
| `GET /api/v1/admin/models/catalog` | Suggested models from the JSON catalog, for the installed services |
| `GET /api/v1/admin/models/inspect` | Resolve a repository URL or reference and read its exact download size from the repository |
| `GET/PATCH/DELETE /api/v1/admin/models/{id}` | Read / rename or edit config / delete (`?purge=true` also removes files from the host) |
| `POST .../{id}/download` | Start a download job (`202`) |
| `POST .../{id}/load`, `/unload` | Start / stop the model |
| `POST .../{id}/default` | Default model for its task |
| `GET /api/v1/admin/jobs[/{id}]` | Download jobs with progress |

## Catalog and repository URLs

Suggested models are not in code. They are read from `config/model_catalog.json` (override with `MODEL_CATALOG_FILE`) every time the Models page opens, so editing the file needs no restart. An invalid file stops startup; a missing file means no suggestions.

```json
{"models": [{"name": "my-model", "task": "tts", "provider": "huggingface", "backend": "mlx_audio",
             "repository_url": "https://huggingface.co/org/repo"}]}
```

`source_ref` is optional when `repository_url` is a Hugging Face (`https://huggingface.co/<org>/<repo>`) or Ollama (`https://ollama.com/library/<model>[:<tag>]`, `https://ollama.com/<user>/<model>[:<tag>]`) URL: it is derived from the URL, and a mismatch is rejected. `openai_whisper` entries give `source_ref` and may carry an informational URL. Registering by URL is how a model is downloaded from a repository: register it, then press Download.

Every model stores its `repository_url` (derived for models found in Ollama). **Check size** on the Models page and `GET /inspect` return the exact download size from the repository (Hugging Face file metadata, or the Ollama registry manifest). Registered models report `size_bytes` on the host: bytes from the Ollama server (`/api/tags`, falling back to the rounded CLI value) or the size of the files in `MODELS_DIR`.

## Providers

| Task | Provider | Backends | Reference |
| --- | --- | --- | --- |
| `llm` | `ollama` | `ollama` | Ollama tag, e.g. `qwen3:4b` |
| `tts` | `huggingface` | `mlx_audio`, `hf_transformers` | repo id, e.g. `mlx-community/Kokoro-82M-bf16` |
| `stt` | `huggingface` | `mlx_whisper`, `hf_transformers` | repo id |
| `stt` | `openai_whisper` | `openai_whisper` | size, e.g. `large-v3-turbo` |

Ollama models are managed by running the `ollama` CLI on the host (`pull`, `run --keepalive`, `stop`, `rm`, `list`, `ps`). Hugging Face models download to `MODELS_DIR/<task>/<repo>`.

## Automatic discovery

Models installed in Ollama (`ollama list`) are registered automatically as `llm` / `ollama` models, so nothing needs to be registered by hand. Discovery runs:

- at startup;
- whenever an admin opens the model list or presses **Sync with Ollama** (`POST /api/v1/admin/models/sync`);
- when staff or the dashboard/playground list models, and when a request names a model the registry doesn't know yet. These runs are throttled to once per 10 seconds.

A model removed from Ollama is marked `registered` (no longer offered) and returns to `downloaded` when installed again. Registered names without a tag match the installed `:latest`. Staff still only see models they are granted, and no default is chosen automatically. Discovery failures (for example Ollama being down) are logged and never break a request. Only runtimes that declare `discovery_provider` take part; Hugging Face models are registered by an admin.

## Behaviour

- Registering a model that is already installed on the host marks it `downloaded`.
- Load and unload act on the host Ollama server or on the in-process engine. Local models also load on first use.
- One default per task (database-enforced). A request without a model uses the default if the caller may use it.
- References are validated per provider; file removal is restricted to `MODELS_DIR`.
- Jobs interrupted by a restart are marked failed on startup.
- Run a single uvicorn worker: loaded engines and rate limits live in process memory.

TTS with Kokoro needs the packages in `requirements.txt` (`misaki`, `spacy`, `en_core_web_sm`, `phonemizer-fork`, `espeakng-loader`). A missing dependency returns a `backend_unavailable` error naming it.
