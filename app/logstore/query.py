"""Search syntax: ``word``, ``"a phrase"``, ``field:value``, ``details.key:value``, ``a,b``, ``prefix*``,
``-exclude``."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.logstore.schema import to_us
from app.logstore.sections import Kind, Level, Section

MAX_QUERY_LENGTH = 500
MAX_TERMS = 20

_ALIASES = {"actor": ("actor_id",), "target": ("target_type", "target_id")}
_FIELDS = frozenset(
    "section kind level actor_id action request_id ip target_type target_id status method path logger message "
    "source".split()
)
_SUBSTRING_FIELDS = frozenset({"message", "path"})
_TOKEN = re.compile(r'(-?)(?:([A-Za-z_][\w.\-]*):)?(?:"([^"]*)"|([^\s"]+))(?=\s|$)')
_UNSAFE_LITERAL = re.compile(r'["\\\x00-\x1f]')


class QueryError(ValueError):
    pass


@dataclass(frozen=True)
class Term:
    field: str | None
    values: tuple[str, ...]
    negate: bool = False

    def matches(self, entry: dict[str, Any]) -> bool:
        if self.field is None:
            found = any(value in text for text in _texts(entry) for value in self.values)
        else:
            found = any(
                self._matches_value(text, value) for text in self._candidates(entry) for value in self.values
            )
        return found != self.negate

    def literals(self) -> tuple[bytes, ...] | None:
        """Byte strings of which at least one must occur in a matching line, if that can be decided."""
        if self.negate:
            return None
        values = [v.removesuffix("*") for v in self.values]
        if not all(v and v.isascii() and not _UNSAFE_LITERAL.search(v) for v in values):
            return None
        return tuple(v.encode() for v in values)

    def _candidates(self, entry: dict[str, Any]) -> Iterator[str]:
        if self.field.startswith("details."):
            value: Any = entry.get("details")
            for part in self.field.split(".")[1:]:
                value = value.get(part) if isinstance(value, dict) else None
            yield from _texts(value)
            return
        for name in _ALIASES.get(self.field, (self.field,)):
            yield from _texts(entry.get(name))

    def _matches_value(self, text: str, value: str) -> bool:
        if value.endswith("*"):
            return text.startswith(value[:-1])
        return value in text if self.field in _SUBSTRING_FIELDS else text == value


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, bool):
        yield "true" if value else "false"
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)
    elif value is not None:
        yield str(value).lower()


def _term(field: str | None, values: Iterable[str], negate: bool = False) -> Term:
    cleaned = tuple(v.lower() for v in values if v)
    if not cleaned:
        raise QueryError(f"empty value for {field or 'search term'}")
    return Term(field, cleaned, negate)


def parse_query(text: str) -> tuple[Term, ...]:
    text = text.strip()
    if len(text) > MAX_QUERY_LENGTH:
        raise QueryError(f"query is longer than {MAX_QUERY_LENGTH} characters")
    terms: list[Term] = []
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match:
            raise QueryError(f"cannot parse query near: {text[position : position + 30]!r}")
        negate, field, quoted, bare = match.groups()
        if field:
            field = field.lower() if not field.lower().startswith("details.") else "details." + field[8:]
            if field not in _FIELDS and field not in _ALIASES and not field.startswith("details."):
                raise QueryError(f"unknown field: {field}")
        elif bare and bare.endswith(":"):
            raise QueryError(f"empty value for {bare[:-1]}")
        if quoted is not None:
            values = (quoted,)
        else:
            values = tuple(bare.split(",")) if field else (bare,)
        terms.append(_term(field, values, negate == "-"))
        if len(terms) > MAX_TERMS:
            raise QueryError(f"query has more than {MAX_TERMS} terms")
        position = match.end()
        while position < len(text) and text[position].isspace():
            position += 1
    return tuple(terms)


@dataclass(frozen=True)
class LogFilter:
    sections: tuple[Section, ...]
    kinds: tuple[Kind, ...]
    terms: tuple[Term, ...] = ()
    start_us: int | None = None
    end_us: int | None = None

    @classmethod
    def build(
        cls,
        *,
        sections: Iterable[Section] = (),
        kinds: Iterable[Kind] = (),
        levels: Iterable[Level] = (),
        query: str = "",
        start: datetime | None = None,
        end: datetime | None = None,
        **exact: str | None,
    ) -> LogFilter:
        """``exact`` holds field filters such as ``action`` or ``actor_id``; commas separate alternatives."""
        terms = list(parse_query(query))
        if levels := tuple(levels):
            terms.append(_term("level", (level.value for level in levels)))
        terms += [_term(name, value.strip().split(",")) for name, value in exact.items() if value and value.strip()]
        return cls(
            tuple(sorted(set(sections) or set(Section))),
            tuple(sorted(set(kinds) or set(Kind))),
            tuple(terms),
            to_us(start) if start else None,
            to_us(end) if end else None,
        )

    def prefilter(self, raw: bytes) -> bool:
        lowered = None
        for term in self.terms:
            if literals := term.literals():
                lowered = lowered or raw.lower()
                if not any(literal in lowered for literal in literals):
                    return False
        return True

    def matches(self, entry: dict[str, Any]) -> bool:
        return all(term.matches(entry) for term in self.terms)
