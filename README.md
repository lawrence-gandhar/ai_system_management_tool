# AI System Management Portal

FastAPI platform that serves LLM, embedding, text-to-speech and speech-to-text models from the local machine. Admins manage models, users, access, limits and analytics in an HTMX portal; staff use the models they are granted from the portal or from their own projects through API keys.

## Features

| Area | What it does |
| --- | --- |
| Services | LLM chat, embeddings, text-to-speech and speech-to-text, including OpenAI-compatible `/v1` routes for chat and embeddings |
| Access | Admin and staff roles, per-user model grants, monthly quotas, rate limits, per-service API keys |
| Models | Register, download, start and stop; models installed in Ollama are found automatically |
| Projects | GitHub repositories with README files, sharing and commit activity; counts and `README.md` [sync automatically](docs/modules/projects.md#automatic-sync) |
| Operations | Usage analytics, host resources, Ollama monitoring, audit trail and searchable logs |

## Layout

| Path | Purpose |
| --- | --- |
| `app/` | Host application: auth, users, API keys, models, usage/analytics, audit, logs, plug-in loader |
| `portal_ui/` | HTMX portal (templates, CSS, JS) mounted at `/portal` |
| `packages/voice_plugin_sdk` | Contracts shared by the host and plug-ins |
| `packages/voice_ollama` | `ollama_health`, `llm` and `embed` plug-ins (host Ollama via CLI and HTTP) |
| `packages/voice_tts` | `tts` plug-in (MLX / Hugging Face) |
| `packages/voice_stt` | `stt` plug-in (MLX Whisper / openai-whisper / Hugging Face) |
| `alembic/` | Database migrations |
| `docs/` | Module documentation |

## Setup

Needs macOS on Apple silicon (for the MLX backends), Python 3.14, an existing PostgreSQL database, [Ollama](https://ollama.com) running on the host, `ffmpeg` and `git`.

```bash
brew install ffmpeg
python3.14 -m venv voice_agent_venv
voice_agent_venv/bin/pip install -r requirements-dev.txt
cp .env.example .env        # set DB_HOST, DB_USER, DB_PASSWD, DATABASE, JWT_SECRET, API_KEY_PEPPER
voice_agent_venv/bin/alembic upgrade head
voice_agent_venv/bin/python -m app.cli create-admin --email admin@example.com
voice_agent_venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

Generate secrets with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Open `http://127.0.0.1:8000/portal` and sign in; the first sign-in requires a password change. A forgotten password is reset with `python -m app.cli reset-password --email <email>`.

To serve the local network in development mode, use `.claude/skills/run-system/run_system.sh` (see [Deployment](docs/modules/deployment.md)).

Microphone recording in the Playground works only over HTTPS (`COOKIE_SECURE=true` with the script above) or on `localhost`.

## Calling the services

Create an API key in the portal for one service and its started models (keys stay masked on the API keys page; the eye button shows one again), then:

| Service | Routes |
| --- | --- |
| LLM | `POST /v1/chat/completions`, `GET /v1/models`, `POST /api/v1/llm/chat`, `/api/v1/llm/generate` ([voice-ollama](packages/voice_ollama/README.md)) |
| Embeddings | `POST /v1/embeddings`, `POST /api/v1/embed` ([Models](docs/modules/models.md#embeddings)) |
| Text to speech | `POST /api/v1/tts`, `GET /api/v1/tts/voices` ([voice-tts](packages/voice_tts/README.md)) |
| Speech to text | `POST /api/v1/stt` ([voice-stt](packages/voice_stt/README.md)) |

```bash
curl http://127.0.0.1:8000/v1/chat/completions -H "Authorization: Bearer vk_..." \
  -H "Content-Type: application/json" -d '{"messages":[{"role":"user","content":"hello"}]}'
```

## Tests

```bash
voice_agent_venv/bin/pytest          # host + all packages
voice_agent_venv/bin/ruff check .
```

## Documentation

Packages: [plug-in SDK](packages/voice_plugin_sdk/README.md) · [Ollama](packages/voice_ollama/README.md) · [TTS](packages/voice_tts/README.md) · [STT](packages/voice_stt/README.md)

[Plug-ins](docs/plugins.md) · [Auth](docs/modules/auth.md) · [Users](docs/modules/users.md) · [API keys](docs/modules/api_keys.md) · [Projects](docs/modules/projects.md) · [Models](docs/modules/models.md) · [Usage & analytics](docs/modules/usage.md) · [Audit](docs/modules/audit.md) · [Logging](docs/modules/logging.md) · [Plugin admin](docs/modules/plugins.md) · [System & Ollama monitoring](docs/modules/system.md) · [Portal UI](docs/modules/portal_ui.md) · [Database](docs/modules/database.md) · [Deployment](docs/modules/deployment.md)
