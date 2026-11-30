#!/bin/sh
f=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("tool_input",{}).get("file_path",""))')
case "$f" in
  */app/db/models/*|*/alembic/versions/*) ;;
  *) exit 0 ;;
esac
cd "$CLAUDE_PROJECT_DIR" || exit 0
out=$(voice_agent_venv/bin/alembic upgrade head 2>&1) || { echo "alembic upgrade failed: $(echo "$out" | tail -3)" >&2; exit 2; }
chk=$(voice_agent_venv/bin/alembic check 2>&1) || { echo "Models changed without a migration; create one with alembic revision --autogenerate, then it is applied automatically. $(echo "$chk" | tail -3)" >&2; exit 2; }
echo "migrations applied: $(voice_agent_venv/bin/alembic current 2>&1 | tail -1)"
