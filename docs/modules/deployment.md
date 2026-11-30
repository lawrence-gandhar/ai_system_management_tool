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

## Ollama

`OLLAMA_HOST` is passed to every `ollama` CLI call and used for HTTP requests. The CLI runs with stdin closed and a timeout (`OLLAMA_CMD_TIMEOUT_S`; pulls use `OLLAMA_PULL_TIMEOUT_S`).

## Running as a service (launchd)

Create `~/Library/LaunchAgents/com.voiceplatform.plist` with `ProgramArguments` set to the venv's `uvicorn` command above, `WorkingDirectory` set to the project (so `.env` is found), `KeepAlive` and `RunAtLoad` true, then `launchctl load` it.

## Backups and retention

Back up the PostgreSQL database, `MODELS_DIR` and `LOG_DIR` (the only copy of the audit trail). `request_logs` grows with traffic and is not pruned automatically; log files are rotated and pruned as described in [Logging](logging.md).
