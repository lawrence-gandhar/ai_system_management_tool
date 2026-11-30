---
name: db-migrate
description: Run, check or create Alembic database migrations for this project against the PostgreSQL database in .env. Use when asked to migrate the DB, apply or upgrade the schema, check migration status, generate a migration after model changes, or roll back.
---

Run all commands from the project root with the project venv: `voice_agent_venv/bin/alembic`. Settings come from `.env` (`DB_HOST`, `DB_USER`, `DB_PASSWD`, `DATABASE`, plus `JWT_SECRET` and `API_KEY_PEPPER`, which the settings loader also requires).

Never print `.env` values or the password. To check configuration, list variable names only: `awk -F= '/^[A-Za-z_]+=/{print $1}' .env`.

## Apply migrations

1. Confirm `.env` defines the four `DB_*`/`DATABASE` names with non-empty values. If any are missing, stop and tell the user which.
2. Show the current state: `voice_agent_venv/bin/alembic current` and `voice_agent_venv/bin/alembic heads`.
3. If the database is behind, preview with `voice_agent_venv/bin/alembic upgrade head --sql` (no connection made) and summarize what will change.
4. Run (no confirmation needed; the user pre-approved) `voice_agent_venv/bin/alembic upgrade head`.
5. Verify: `voice_agent_venv/bin/alembic current` shows the head revision, and `voice_agent_venv/bin/alembic check` reports "No new upgrade operations detected".

Report connection failures plainly (host unreachable, authentication failed, database missing) without echoing credentials.

## Create a migration after model changes

1. Edit models under `app/db/models/` and export new ones in `app/db/models/__init__.py`.
2. `voice_agent_venv/bin/alembic revision --autogenerate -m "<short description>"` (needs a database at the current head so the diff is accurate).
3. Review the generated file in `alembic/versions/`: remove the autogenerate comments, check types, indexes, constraints and `downgrade()`, and make sure no unrelated drops appear.
4. Run `voice_agent_venv/bin/alembic upgrade head --sql` to confirm it renders, then apply as above.

## Roll back

Only when the user explicitly asks. State which revision `alembic downgrade -1` (or the named target) will remove and what data it drops, get confirmation, then run it. Never downgrade as a fix for a failed upgrade without asking.

## Rules

- Do not edit a migration that has already been applied to a shared database; add a new one.
- Do not run `alembic stamp` or edit the `alembic_version` table unless the user asks.
- After applying, run `voice_agent_venv/bin/pytest -q` only if models or migrations changed in this session.
