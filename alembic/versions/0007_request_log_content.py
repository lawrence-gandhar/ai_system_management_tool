"""record the input and output text of service requests

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-30 10:00:00
"""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("request_logs", sa.Column("input_text", sa.Text(), nullable=True))
    op.add_column("request_logs", sa.Column("output_text", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("request_logs", "output_text")
    op.drop_column("request_logs", "input_text")
