import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.types import as_utc, utcnow
from app.logstore.context import request_context
from app.logstore.redact import redact
from app.logstore.sections import Kind, Level, Section

VERSION = 1
MAX_LINE_BYTES = 256 * 1024
_TRUNCATE_STEPS = (32768, 4096, 512)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICRO = timedelta(microseconds=1)
_TS_PREFIX = b'{"ts":"'
_TS_END = len(_TS_PREFIX) + 27
_WARNING_ACTIONS = frozenset(
    {
        "auth.login_failed",
        "auth.login_locked",
        "api_key.auth_failed",
        "ollama.offline",
        "ollama.connectivity_failed",
    }
)


@dataclass(frozen=True)
class Record:
    section: Section
    kind: Kind
    ts_us: int
    body: dict[str, Any]


def to_us(value: datetime) -> int:
    return (as_utc(value) - _EPOCH) // _MICRO


def from_us(value: int) -> datetime:
    return _EPOCH + timedelta(microseconds=value)


def format_ts(ts_us: int) -> str:
    return from_us(ts_us).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def line_ts(raw: bytes) -> int | None:
    """Read the timestamp of an encoded line without parsing its JSON."""
    if not raw.startswith(_TS_PREFIX) or raw[_TS_END : _TS_END + 1] != b'"':
        return None
    try:
        return to_us(datetime.fromisoformat(raw[len(_TS_PREFIX) : _TS_END].decode("ascii")))
    except ValueError:
        return None


def audit_level(action: str) -> Level:
    return Level.WARNING if action in _WARNING_ACTIONS else Level.INFO


def audit_message(action: str, details: Any) -> str:
    return str((details.get("description") if isinstance(details, dict) else None) or action)


def build_record(
    section: Section,
    kind: Kind,
    level: Level,
    message: str,
    *,
    ts: datetime | None = None,
    **fields: Any,
) -> Record:
    context = request_context.get()
    body = {
        "v": VERSION,
        "section": section.value,
        "kind": kind.value,
        "level": level.value,
        "message": message,
        "request_id": context.request_id,
        "source": context.source,
        **fields,
    }
    body = redact({k: v for k, v in body.items() if v is not None})
    return Record(section, kind, to_us(ts or utcnow()), body)


def _dump(body: dict[str, Any], ts_us: int) -> bytes:
    text = json.dumps({"ts": format_ts(ts_us), **body}, ensure_ascii=False, separators=(",", ":"), default=str)
    return text.encode("utf-8", "backslashreplace") + b"\n"


def _shorten(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, dict):
        return {k: _shorten(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_shorten(v, limit) for v in value]
    return value


def encode(body: dict[str, Any], ts_us: int) -> bytes:
    """Serialise one entry as a JSON line no longer than ``MAX_LINE_BYTES``."""
    line = _dump(body, ts_us)
    for limit in _TRUNCATE_STEPS:
        if len(line) <= MAX_LINE_BYTES:
            return line
        line = _dump({**_shorten(body, limit), "truncated": True}, ts_us)
    if len(line) <= MAX_LINE_BYTES:
        return line
    slim = {k: v for k, v in body.items() if k not in ("details", "exception")}
    return _dump({**_shorten(slim, _TRUNCATE_STEPS[-1]), "truncated": True}, ts_us)
