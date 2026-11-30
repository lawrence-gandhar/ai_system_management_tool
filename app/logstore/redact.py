import re
from typing import Any

MASK = "[redacted]"
_MAX_DEPTH = 20

_SENSITIVE_KEY = re.compile(r"(?:^|_)(?:password|passwd|secret|token|authorization|cookie|api_key|pepper)$")

_PATTERNS = (
    (re.compile(r"\b(vk_[0-9A-Za-z]+)_[0-9A-Za-z_\-]+"), rf"\1_{MASK}"),
    (re.compile(r"\b(bearer)\s+[0-9A-Za-z._~+/=\-]{8,}", re.IGNORECASE), rf"\1 {MASK}"),
    (re.compile(r"(?<![0-9A-Za-z_\-])eyJ[0-9A-Za-z_\-]+\.[0-9A-Za-z_\-]+\.[0-9A-Za-z_\-]+"), MASK),
    (re.compile(r"(\b[a-z][a-z0-9+.\-]{1,20}://[^/\s:@]*):[^/\s@]+@", re.IGNORECASE), rf"\1:{MASK}@"),
    (
        re.compile(r"((?:^|[?&])(?:access_token|token|api_key|password|secret|key)=)[^&\s]+", re.IGNORECASE),
        rf"\1{MASK}",
    ),
)


def _is_sensitive(key: str) -> bool:
    return _SENSITIVE_KEY.search(key.lower().replace("-", "_")) is not None


def redact_text(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact(value: Any, _depth: int = 0) -> Any:
    """Return a JSON-safe copy of ``value`` with secrets masked."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if _depth >= _MAX_DEPTH:
        return "[too deep]"
    if isinstance(value, dict):
        return {
            str(k): MASK
            if _is_sensitive(str(k)) and v not in (None, "") and not isinstance(v, bool)
            else redact(v, _depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [redact(item, _depth + 1) for item in value]
    return redact_text(str(value))
