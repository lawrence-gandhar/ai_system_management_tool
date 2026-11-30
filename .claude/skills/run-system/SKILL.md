---
name: run-system
description: Start, restart, stop or check Ollama (as a macOS service on 0.0.0.0:11434) and the app (uvicorn reload mode on 0.0.0.0:8000). Use when asked to run, start, boot, restart, stop or check the status of the system, application, server or Ollama.
---

From the project root:

```bash
.claude/skills/run-system/run_system.sh [start|restart|stop|status]
```

Default is `start`. Run it with a 3 minute timeout.

| Action | Effect |
|---|---|
| `start` | Starts Ollama and the app only if they are not already running as configured; healthy ones are left alone |
| `restart` | Restarts the app, and starts Ollama if needed |
| `stop` | Stops the app only; the Ollama service stays up |
| `status` | App health, Ollama service, listening addresses, loaded models |

The script does not touch the database. Use the `db-migrate` skill for migrations.

## Ollama service

- LaunchAgent `local.ollama.serve` (`~/Library/LaunchAgents/local.ollama.serve.plist`): starts at login and restarts if it exits. Log: `~/.ollama/logs/service.log`.
- Installing it stops the Ollama desktop app. Its own "open at login" entry should be off, or both compete for the port.
- Remove it: `launchctl bootout gui/$(id -u)/local.ollama.serve`, then delete the plist.

## Configuration

- Listen addresses: `APP_HOST`, `APP_PORT`, `OLLAMA_LISTEN` environment variables override `0.0.0.0`, `8000`, `0.0.0.0:11434`.
- `OLLAMA_HOST` in `.env` is the address the app connects to: `127.0.0.1:11434`.
- `COOKIE_SECURE` in `.env` picks the scheme: `true` serves HTTPS with `certs/server.crt` (recreated when expiring or when this machine's IP changes); `false` serves plain HTTP, so passwords and API keys cross the network unencrypted. Run `start` after changing it.
- App console output: `logs/server-console.log`.

## Behaviour to report

- Replacing a running Ollama reloads the models it held. Models are not restored after a reboot; start them from the portal.
- Ollama has no authentication: anyone who can reach port 11434 can use it.
- On failure, report the script's error and the relevant log lines. Do not kill other processes or change `.env` to work around it without asking.
