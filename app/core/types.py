from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, Field

Password = Annotated[str, Field(min_length=1, max_length=128)]
Page = Annotated[int, Field(ge=1)]
PageSize = Annotated[int, Field(ge=1, le=200)]


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class Paged[T](BaseModel):
    items: list[T]
    total: int
    page: int
    size: int
