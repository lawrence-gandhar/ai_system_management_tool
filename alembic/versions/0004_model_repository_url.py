"""model repository url

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-24 19:00:00
"""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_models", sa.Column("repository_url", sa.String(length=500), nullable=True))
    models = sa.table(
        "ai_models",
        sa.column("provider", sa.String),
        sa.column("source_ref", sa.String),
        sa.column("repository_url", sa.String),
    )
    namespaced = models.c.source_ref.like("%/%")
    for provider, prefix, condition in (
        ("huggingface", "https://huggingface.co/", sa.true()),
        ("ollama", "https://ollama.com/", namespaced),
        ("ollama", "https://ollama.com/library/", sa.not_(namespaced)),
    ):
        op.execute(
            models.update()
            .where(models.c.provider == provider, condition)
            .values(repository_url=sa.literal(prefix) + models.c.source_ref)
        )


def downgrade() -> None:
    op.drop_column("ai_models", "repository_url")
