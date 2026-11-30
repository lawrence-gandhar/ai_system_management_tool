from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AuditOut(BaseModel):
    id: str
    ts: datetime
    section: str
    level: str
    actor_id: str | None = None
    action: str
    target_type: str | None = None
    target_id: str | None = None
    details: dict[str, Any] = {}
    client_ip: str | None = None
    request_id: str | None = None
    source: str | None = None

    @classmethod
    def from_entry(cls, entry: dict[str, Any]) -> AuditOut:
        return cls.model_validate({**entry, "client_ip": entry.get("ip")})
