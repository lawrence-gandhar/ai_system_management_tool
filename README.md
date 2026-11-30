# AI System Management Portal

FastAPI platform that serves LLM, text-to-speech and speech-to-text models from the local machine. Admins manage models, users, access, limits and analytics in an HTMX portal; staff use the models they are granted from the portal or from their own projects through API keys.

## Layout

| Path | Purpose |
| --- | --- |
| `app/` | Host application: auth, users, API keys, models, usage/analytics, audit, logs, plug-in loader |
| `portal_ui/` | HTMX portal (templates, CSS, JS) mounted at `/portal` |
| `packages/voice_plugin_sdk` | Contracts shared by the host and plug-ins |
| `packages/voice_ollama` | `ollama_health` and `llm` plug-ins (host Ollama via CLI and HTTP) |
| `packages/voice_tts` | `tts` plug-in (MLX / Hugging Face) |
| `packages/voice_stt` | `stt` plug-in (MLX Whisper / openai-whisper / Hugging Face) |
| `alembic/` | Database migrations |
| `docs/` | Module documentation |

## Setup

```bash
brew install ffmpeg
python3.14 -m venv voice_agent_venv
voice_agent_venv/bin/pip install -r requirements-dev.txt
cp .env.example .env        # set DB_HOST, DB_USER, DB_PASSWD, DATABASE, JWT_SECRET, API_KEY_PEPPER
voice_agent_venv/bin/alembic upgrade head
voice_agent_venv/bin/python -m app.cli create-admin --email admin@example.com
voice_agent_venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

Generate secrets with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Ollama must be installed and running on the host. Open `http://127.0.0.1:8000/portal` and sign in; the first sign-in requires a password change.

## Tests

```bash
voice_agent_venv/bin/pytest          # host + all packages
voice_agent_venv/bin/ruff check .
```

## Documentation

[Plug-ins](docs/plugins.md) · [Auth](docs/modules/auth.md) · [Users](docs/modules/users.md) · [API keys](docs/modules/api_keys.md) · [Projects](docs/modules/projects.md) · [Models](docs/modules/models.md) · [Usage & analytics](docs/modules/usage.md) · [Audit](docs/modules/audit.md) · [Logging](docs/modules/logging.md) · [Plugin admin](docs/modules/plugins.md) · [Portal UI](docs/modules/portal_ui.md) · [Database](docs/modules/database.md) · [Deployment](docs/modules/deployment.md)
