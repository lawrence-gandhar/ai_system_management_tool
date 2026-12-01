"""Audit events are staged on the session and written to the audit log files only after a successful commit."""

import uuid
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.logstore.pipeline import get_pipeline
from app.logstore.schema import audit_level, audit_message, build_record
from app.logstore.sections import Kind, section_for_action

_PENDING = "audit_pending"


def record(
    session: AsyncSession,
    actor_id: uuid.UUID | None,
    action: str,
    *,
    target_type: str | None = None,
    target_id: str | uuid.UUID | int | None = None,
    details: dict[str, Any] | None = None,
    ip: str | None = None,
) -> None:
    details = details or {}
    entry = build_record(
        section_for_action(action),
        Kind.AUDIT,
        audit_level(action),
        audit_message(action, details),
        action=action,
        actor_id=str(actor_id) if actor_id else None,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        details=details,
        ip=ip,
    )
    sync = session.sync_session
    if not sync.in_transaction():
        sync.begin()
    sync.info.setdefault(_PENDING, []).append(entry)


@event.listens_for(Session, "before_commit")
def _require_writable_log(session: Session) -> None:
    if pending := session.info.get(_PENDING):
        get_pipeline().ensure_writable(pending)


@event.listens_for(Session, "after_commit")
def _write_committed(session: Session) -> None:
    if not session.in_nested_transaction() and (pending := session.info.pop(_PENDING, None)):
        get_pipeline().write_now(pending)


@event.listens_for(Session, "after_transaction_end")
def _discard_uncommitted(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:
        session.info.pop(_PENDING, None)
