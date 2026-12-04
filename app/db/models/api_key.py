import uuid
from datetime import datetime

from sqlalchemy import JSON, Column, ForeignKey, String, Table, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.types import utcnow
from app.db.base import Base
from app.db.models.ai_model import AIModel

api_key_models = Table(
    "api_key_models",
    Base.metadata,
    Column("api_key_id", ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True),
    Column("model_id", ForeignKey("ai_models.id", ondelete="CASCADE"), primary_key=True),
)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    key_hash: Mapped[str] = mapped_column(String(64))
    key_encrypted: Mapped[str | None] = mapped_column(Text, deferred=True)
    services: Mapped[list[str]] = mapped_column(JSON)
    restricted: Mapped[bool] = mapped_column(default=False, server_default=false())
    models: Mapped[list[AIModel]] = relationship(secondary=api_key_models, lazy="selectin", order_by=AIModel.name)
    expires_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
