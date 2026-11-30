"""move audit logs from the database into log files

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-26 10:00:00
"""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

BATCH = 1000

audit_logs = sa.table(
    "audit_logs",
    sa.column("id", sa.BigInteger()),
    sa.column("ts", sa.DateTime(timezone=True)),
    sa.column("actor_id", sa.Uuid()),
    sa.column("action", sa.String()),
    sa.column("target_type", sa.String()),
    sa.column("target_id", sa.String()),
    sa.column("details", sa.JSON()),
    sa.column("client_ip", sa.String()),
)

_OFFLINE_GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM audit_logs) THEN
        RAISE EXCEPTION 'audit_logs has rows; run "alembic upgrade head" against the database to export them';
    END IF;
END $$
"""


def _rows(bind: sa.Connection) -> Iterator[dict[str, Any]]:
    order = (audit_logs.c.ts, audit_logs.c.id)
    query = sa.select(audit_logs).order_by(*order).limit(BATCH)
    batch = bind.execute(query).mappings().all()
    while batch:
        yield from (dict(row) for row in batch)
        ts, row_id = batch[-1]["ts"], batch[-1]["id"]
        after = sa.or_(audit_logs.c.ts > ts, sa.and_(audit_logs.c.ts == ts, audit_logs.c.id > row_id))
        batch = bind.execute(query.where(after)).mappings().all()


def _export(bind: sa.Connection) -> None:
    from app.core.config import get_settings
    from app.core.types import utcnow
    from app.logstore.legacy import export_rows

    settings = get_settings()
    cutoff = utcnow() - timedelta(days=settings.log_audit_retention_days)
    report = export_rows(_rows(bind), settings.log_dir, cutoff)
    print(
        f"exported {report.rows} audit rows to {settings.log_dir} "
        f"({report.older_than_cutoff} older than the retention period)"
    )


def upgrade() -> None:
    if op.get_context().as_sql:
        op.execute(_OFFLINE_GUARD)
    else:
        bind = op.get_bind()
        if bind.dialect.name == "postgresql":
            op.execute("LOCK TABLE audit_logs IN ACCESS EXCLUSIVE MODE")
        if bind.execute(sa.select(audit_logs.c.id).limit(1)).first() is not None:
            _export(bind)
    op.drop_table("audit_logs")


def downgrade() -> None:
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=True),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("client_ip", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name=op.f("fk_audit_logs_actor_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
    )
    op.create_index(op.f("ix_audit_logs_action"), "audit_logs", ["action"], unique=False)
    op.create_index("ix_audit_logs_actor_ts", "audit_logs", ["actor_id", "ts"], unique=False)
    op.create_index(op.f("ix_audit_logs_ts"), "audit_logs", ["ts"], unique=False)
    if not op.get_context().as_sql:
        _restore(op.get_bind())


def _restore(bind: sa.Connection) -> None:
    from app.core.config import get_settings
    from app.logstore.legacy import read_rows

    users = sa.table("users", sa.column("id", sa.Uuid()))
    known = set(bind.scalars(sa.select(users.c.id)))
    batch: list[dict[str, Any]] = []
    for row in read_rows(get_settings().log_dir):
        batch.append({**row, "actor_id": row["actor_id"] if row["actor_id"] in known else None})
        if len(batch) >= BATCH:
            bind.execute(sa.insert(audit_logs), batch)
            batch = []
    if batch:
        bind.execute(sa.insert(audit_logs), batch)
    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                "SELECT setval(pg_get_serial_sequence('audit_logs', 'id'), "
                "COALESCE((SELECT max(id) FROM audit_logs), 0) + 1, false)"
            )
        )
