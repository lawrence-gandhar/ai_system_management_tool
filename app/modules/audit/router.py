import uuid
from datetime import datetime

from fastapi import APIRouter

from app.core.deps import Admin
from app.core.types import PageSize
from app.logstore.reader import full
from app.logstore.sections import Kind
from app.modules.audit.schemas import AuditOut
from app.modules.logs.router import FieldValue, Logs, Token
from app.modules.logs.schemas import CursorPage
from app.modules.logs.service import build_filter

router = APIRouter(prefix="/admin/audit", tags=["admin: audit"])


@router.get("", response_model=CursorPage[AuditOut])
async def list_audit(
    _: Admin,
    logs: Logs,
    actor_id: uuid.UUID | None = None,
    action: FieldValue = None,
    start: datetime | None = None,
    end: datetime | None = None,
    cursor: Token | None = None,
    limit: PageSize = 50,
):
    flt = build_filter(
        kinds=[Kind.AUDIT],
        start=start,
        end=end,
        actor_id=str(actor_id) if actor_id else None,
        action=action,
    )
    page = await logs.search(flt, cursor=cursor, limit=limit, project=full)
    return CursorPage[AuditOut](**{**vars(page), "items": [AuditOut.from_entry(e) for e in page.items]})
