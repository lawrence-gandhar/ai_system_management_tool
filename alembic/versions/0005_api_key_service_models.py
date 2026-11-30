"""api keys scoped to selected models

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-25 10:00:00
"""

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("restricted", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "api_key_models",
        sa.Column("api_key_id", sa.Uuid(), nullable=False),
        sa.Column("model_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["api_key_id"], ["api_keys.id"], name=op.f("fk_api_key_models_api_key_id_api_keys"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["model_id"], ["ai_models.id"], name=op.f("fk_api_key_models_model_id_ai_models"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("api_key_id", "model_id", name=op.f("pk_api_key_models")),
    )


def downgrade() -> None:
    op.drop_table("api_key_models")
    op.drop_column("api_keys", "restricted")
