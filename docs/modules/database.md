# Database (`app/db`, `alembic/`)

PostgreSQL through SQLAlchemy 2.x (async, asyncpg) and Alembic. Set `DB_HOST`, `DB_USER`, `DB_PASSWD` and `DATABASE` (the database name); the connection uses the default PostgreSQL port 5432 and escapes special characters in the password. `DB_HOST` is the host name only.

| Table | Purpose |
| --- | --- |
| `users` | Accounts, role, lockout state, `token_version`, rate limit, `deleted_at` (soft delete) |
| `api_keys` | Key prefix, HMAC hash, services, expiry, revocation |
| `ai_models`, `model_download_jobs` | Model registry (one default per task) and download progress |
| `user_service_grants`, `user_model_grants`, `quotas` | Per-user access and monthly limits |
| `usage_counters`, `request_logs` | Monthly totals and per-request analytics |
| `plugin_configs` | Plug-in enabled state |
| `projects`, `project_members`, `project_readmes` | GitHub projects, sharing and README files ([projects.md](projects.md)) |
| `project_activity`, `project_commit_days` | Last history refresh and daily commit counts per author |

Audit entries and logs are files, not tables; see [logging.md](logging.md).

## Migrations

```bash
alembic upgrade head                                   # apply
alembic revision --autogenerate -m "describe change"   # after editing app/db/models
alembic check                                          # fails if models and migrations differ
alembic upgrade head --sql                             # render SQL without a database
```

Migrations read the same `DB_*` settings through the app settings, so the same `.env` applies. Add new tables under `app/db/models/` and export them in `__init__.py`.
