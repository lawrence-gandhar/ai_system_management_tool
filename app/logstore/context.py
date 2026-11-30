from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class RequestContext:
    request_id: str | None = None
    source: str = "system"


_UNBOUND = RequestContext()

request_context: ContextVar[RequestContext] = ContextVar("request_context", default=_UNBOUND)
