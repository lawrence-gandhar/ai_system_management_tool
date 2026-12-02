# Deployment

The app runs directly on the host (no containers) so the MLX backends use the Apple GPU. Ollama runs on the same host; PostgreSQL is external.

## Run

```bash
alembic upgrade head
uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

- Use one worker: loaded models and rate limits are per process.
- Bind to `127.0.0.1` and put a TLS-terminating reverse proxy in front for remote access. Keep `COOKIE_SECURE=true` and start uvicorn with `--proxy-headers --forwarded-allow-ips <proxy ip>` so client IPs in logs and rate limits are correct.
- `ENABLE_DOCS=true` exposes `/docs` and `/openapi.json`; leave it off in production.
- `CORS_ORIGINS` is an allow-list (JSON list); `*` is rejected.
- `ffmpeg` and `ffprobe` must be on `PATH` for speech-to-text.

## Settings

Settings are read from `.env`; [`.env.example`](../../.env.example) lists the common ones. Each module's document describes its own. General ones:

| Setting | Default | Purpose |
| --- | --- | --- |
| `APP_NAME` | `AI System Management Portal` | Name shown in the portal |
| `DEFAULT_RATE_LIMIT_RPM` | `60` | Service requests per minute for users without their own limit |
| `MAX_REQUEST_MB` | `100` | Largest request body |

## Local network (development)

```bash
.claude/skills/run-system/run_system.sh [start|restart|stop|status]
```

Runs Ollama as a launchd service on `0.0.0.0:11434` and the app in reload mode on `0.0.0.0:8000` (`OLLAMA_LISTEN`, `APP_HOST`, `APP_PORT` override these). It does not run migrations. App output goes to `logs/server-console.log`.

- `COOKIE_SECURE=true` serves HTTPS with a self-signed certificate in `certs/`; `false` serves plain HTTP, so passwords and API keys cross the network unencrypted, and browsers block Playground microphone recording except on `localhost`.
- Ollama has no authentication: anyone who can reach port 11434 can use it, bypassing the portal's access control and quotas.

This is not the production setup described under Run.

## Git

Project commit activity needs `git` on the server and outbound HTTPS to `github.com` (see [projects.md](projects.md)).

## Ollama

`OLLAMA_HOST` is passed to every `ollama` CLI call and used for HTTP requests. The CLI runs with stdin closed and a timeout (`OLLAMA_CMD_TIMEOUT_S`; pulls use `OLLAMA_PULL_TIMEOUT_S`).

## Running as a service (launchd)

Create `~/Library/LaunchAgents/com.voiceplatform.plist` with `ProgramArguments` set to the venv's `uvicorn` command above, `WorkingDirectory` set to the project (so `.env` is found), `KeepAlive` and `RunAtLoad` true, then `launchctl load` it.

## Backups and retention

Back up the PostgreSQL database, `MODELS_DIR` and `LOG_DIR` (the only copy of the audit trail). `request_logs` grows with traffic and is not pruned automatically; log files are rotated and pruned as described in [Logging](logging.md).
