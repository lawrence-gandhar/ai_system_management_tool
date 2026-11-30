"""index request logs by model

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-24 18:00:00
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_request_logs_model_ts", "request_logs", ["model_name", "ts"])


def downgrade() -> None:
    op.drop_index("ix_request_logs_model_ts", table_name="request_logs")
