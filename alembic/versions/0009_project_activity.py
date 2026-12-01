"""commit activity of project repositories

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30 12:00:00
"""

import sqlalchemy as sa

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_activity",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("repository_url", sa.String(300), nullable=False),
        sa.Column("last_commit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error", sa.String(300), nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_project_activity_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("project_id", name=op.f("pk_project_activity")),
    )
    op.create_table(
        "project_commit_days",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("author_email", sa.String(320), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("author_name", sa.String(200), nullable=False),
        sa.Column("commits", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_project_commit_days_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("project_id", "author_email", "day", name=op.f("pk_project_commit_days")),
    )
    op.create_index(op.f("ix_project_commit_days_day"), "project_commit_days", ["day"])


def downgrade() -> None:
    op.drop_table("project_commit_days")
    op.drop_table("project_activity")
