"""allow embedding models

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-30 15:00:00
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _allow_tasks(condition: str) -> None:
    with op.batch_alter_table("ai_models") as batch:
        batch.drop_constraint(op.f("ck_ai_models_task"), type_="check")
        batch.create_check_constraint(op.f("ck_ai_models_task"), condition)


def upgrade() -> None:
    _allow_tasks("task in ('llm','tts','stt','embed')")


def downgrade() -> None:
    op.execute("update ai_models set task = 'llm', is_default = false where task = 'embed'")
    _allow_tasks("task in ('llm','tts','stt')")
