"""Lazy reads: reverse chunks for plain segments, one indexed block at a time for compressed ones."""

import base64
import binascii
import heapq
import json
import os
import time
import zlib
from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from pydantic import BaseModel, ValidationError

from app.logstore.query import LogFilter
from app.logstore.schema import MAX_LINE_BYTES, format_ts, line_ts
from app.logstore.sections import Kind, Section
from app.logstore.segments import (
    PLAIN,
    READ_BYTES,
    SEALED,
    Block,
    Segment,
    list_segments,
    open_read,
    read_block,
    read_lines,
    sealed_index,
    segment_path,
    stream_dir,
)
from app.logstore.writer import last_line_ts

PREVIEW_CHARS = 300
MAX_TOKEN_LENGTH = 8192
_FOREVER = 2**62
_PREVIEW_FIELDS = (
    "section kind level action target_type target_id actor_id ip request_id source method path status duration_ms "
    "logger"
).split()

Projection = Callable[[str, dict[str, Any]], dict[str, Any]]


class CursorError(ValueError):
    pass


@dataclass
class Budget:
    max_bytes: int | None = None
    seconds: float | None = None
    used: int = 0

    def __post_init__(self) -> None:
        self._deadline = time.monotonic() + self.seconds if self.seconds is not None else None

    @property
    def exhausted(self) -> bool:
        if self.max_bytes is not None and self.used >= self.max_bytes:
            return True
        return self._deadline is not None and time.monotonic() >= self._deadline


@dataclass
class Stats:
    budget: Budget
    skipped: int = 0


@dataclass(frozen=True)
class Page:
    items: list[dict[str, Any]]
    next_cursor: str | None = None
    tail_cursor: str | None = None
    partial: bool = False
    searched_to: str | None = None
    skipped: int = 0


class _Before(BaseModel):
    ts: int
    stream: str


class _After(BaseModel):
    streams: dict[str, int]


def _encode_token(data: str) -> str:
    return base64.urlsafe_b64encode(data.encode()).decode().rstrip("=")


def _decode_token(token: str) -> str:
    if len(token) > MAX_TOKEN_LENGTH:
        raise CursorError("invalid cursor")
    try:
        return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
    except (binascii.Error, ValueError) as exc:
        raise CursorError("invalid cursor") from exc


def _parse_cursor[T: BaseModel](model: type[T], token: str) -> T:
    try:
        return model.model_validate_json(_decode_token(token))
    except ValidationError as exc:
        raise CursorError("invalid cursor") from exc


def _stream_key(section: Section, kind: Kind) -> str:
    return f"{section.value}/{kind.value}"


def entry_id(stream: str, ts: int) -> str:
    return _encode_token(f"{stream}/{ts}")


def full(identifier: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {"id": identifier, **entry}


def preview(identifier: str, entry: dict[str, Any]) -> dict[str, Any]:
    message = str(entry.get("message", ""))
    return {
        "id": identifier,
        "ts": entry.get("ts"),
        "message": message[:PREVIEW_CHARS],
        "truncated": len(message) > PREVIEW_CHARS or bool(entry.get("truncated")),
        **{name: entry.get(name) for name in _PREVIEW_FIELDS},
    }


def _line_start(handle: BinaryIO, offset: int, size: int) -> tuple[int, int] | None:
    """First timestamped line starting after ``offset`` as ``(position, ts)``."""
    handle.seek(offset)
    handle.readline(MAX_LINE_BYTES + 1)
    for _ in range(100):
        position = handle.tell()
        line = handle.readline(MAX_LINE_BYTES + 1)
        if position >= size or not line.endswith(b"\n"):
            return None
        if (ts := line_ts(line)) is not None:
            return position, ts
    return None


def _bisect(handle: BinaryIO, size: int, after: int) -> tuple[int, int]:
    """Byte range ``(low, high)``: lines before ``low`` have ts <= ``after``; lines from ``high`` have ts > it."""
    low, high, floor, ceiling = 0, size, 0, size
    while ceiling - floor > READ_BYTES:
        middle = (floor + ceiling) // 2
        found = _line_start(handle, middle, size)
        if found is None:
            break
        position, ts = found
        if ts > after:
            ceiling, high = middle, min(high, position)
        else:
            floor, low = middle, max(low, position)
    return low, high


def _reverse_lines(handle: BinaryIO, end: int, stats: Stats) -> Iterator[bytes]:
    """Newline-terminated lines of ``[0, end)``, newest first; an unterminated tail is ignored."""
    position, carry, terminated, oversized = end, b"", False, False
    while position:
        size = min(READ_BYTES, position)
        position -= size
        chunk = os.pread(handle.fileno(), size, position)
        stats.budget.used += len(chunk)
        parts = (chunk + carry).split(b"\n")
        carry = parts[0]
        complete = parts[1:]
        if complete:
            tail = complete.pop()
            if not terminated:
                terminated = True
            elif oversized or len(tail) > MAX_LINE_BYTES:
                stats.skipped += 1
            elif tail:
                complete.append(tail)
            oversized = False
        yield from reversed(complete)
        if len(carry) > MAX_LINE_BYTES:
            oversized, carry = True, b""
    if terminated and carry and not oversized:
        yield carry


class _StreamFiles:
    """The segments of one stream, resolved at open time so concurrent compression is transparent."""

    def __init__(self, directory: Path, stats: Stats):
        self.directory = directory
        self.stats = stats

    def backward(self, segments: list[Segment], low: int, high: int) -> Iterator[tuple[int, bytes]]:
        """Lines with ``low <= ts <= high`` from newest to oldest."""
        for segment in reversed(segments):
            if (yield from self._segment_backward(segment.stem, low, high)):
                return

    def forward(self, segments: list[Segment], after: int) -> Iterator[tuple[int, bytes]]:
        """Lines with ``ts > after`` from oldest to newest."""
        first = len(segments)
        while first and (self.last_ts(segments[first - 1].stem) or _FOREVER) > after:
            first -= 1
        for segment in segments[first:]:
            for ts, line in self._stamped(self._lines_forward(segment.stem, after)):
                if ts > after:
                    yield ts, line

    def last_ts(self, stem: str) -> int | None:
        try:
            if not segment_path(self.directory, stem, SEALED).exists():
                with open_read(segment_path(self.directory, stem, PLAIN)) as handle:
                    return last_line_ts(handle.fileno(), os.fstat(handle.fileno()).st_size)
        except FileNotFoundError:
            pass
        try:
            return sealed_index(self.directory, stem).max_ts or None
        except FileNotFoundError:
            return None

    def _stamped(self, lines: Iterable[bytes]) -> Iterator[tuple[int, bytes]]:
        for line in lines:
            if not line.strip():
                continue
            ts = line_ts(line)
            if ts is None:
                self.stats.skipped += 1
            else:
                yield ts, line.rstrip(b"\n")

    def _open(self, stem: str) -> tuple[BinaryIO, bool] | None:
        for suffix in (SEALED, PLAIN, SEALED):
            try:
                handle = os.fdopen(
                    os.open(segment_path(self.directory, stem, suffix), os.O_RDONLY | os.O_NOFOLLOW), "rb"
                )
            except FileNotFoundError:
                continue
            return handle, suffix == SEALED
        return None

    def _segment_backward(self, stem: str, low: int, high: int) -> Generator[tuple[int, bytes], None, bool]:
        """Returns ``True`` once entries older than ``low`` are reached, so older segments can be left closed."""
        if (opened := self._open(stem)) is None:
            return False
        handle, sealed = opened
        with handle:
            if not sealed:
                size = os.fstat(handle.fileno()).st_size
                end = size if high >= _FOREVER else _bisect(handle, size, high)[1]
                return (yield from self._within(_reverse_lines(handle, end, self.stats), low, high))
            index = sealed_index(self.directory, stem)
            self.stats.skipped += not index.complete
            for block in reversed(index.blocks):
                if block.max_ts < low:
                    return True
                if block.min_ts <= high:
                    lines = reversed(self._block(handle, block))
                    if (yield from self._within(lines, low, high)):
                        return True
            return False

    def _within(
        self, lines: Iterable[bytes], low: int, high: int
    ) -> Generator[tuple[int, bytes], None, bool]:
        for ts, line in self._stamped(lines):
            if ts < low:
                return True
            if ts <= high:
                yield ts, line
        return False

    def _lines_forward(self, stem: str, after: int) -> Iterator[bytes]:
        if (opened := self._open(stem)) is None:
            return
        handle, sealed = opened
        with handle:
            if not sealed:
                handle.seek(_bisect(handle, os.fstat(handle.fileno()).st_size, after)[0])
                for line in read_lines(handle, keep_partial=False):
                    self.stats.budget.used += len(line)
                    yield line
                return
            for block in sealed_index(self.directory, stem).blocks:
                if block.max_ts > after:
                    yield from self._block(handle, block)

    def _block(self, handle: BinaryIO, block: Block) -> list[bytes]:
        try:
            data = read_block(handle, block)
        except (OSError, EOFError, zlib.error):
            self.stats.skipped += 1
            return []
        self.stats.budget.used += len(data)
        return data.split(b"\n")


class LogReader:
    def __init__(self, root: Path):
        self.root = root

    def search(
        self,
        flt: LogFilter,
        *,
        limit: int,
        budget: Budget,
        cursor: str | None = None,
        project: Projection = preview,
    ) -> Page:
        """Newest-first matches older than ``cursor``, merged across streams."""
        before = _parse_cursor(_Before, cursor) if cursor else None
        stats = Stats(budget)
        tail = self.tail_cursor(flt) if before is None else None
        low = flt.start_us or 0
        heap: list = []
        for rank, (stream, directory) in enumerate(self._streams(flt)):
            high = _FOREVER if flt.end_us is None else flt.end_us
            if before is not None:
                high = min(high, before.ts if stream < before.stream else before.ts - 1)
            files = _StreamFiles(directory, stats)
            segments = list_segments(directory)
            for legacy in (False, True):
                group = [s for s in segments if s.legacy is legacy]
                if group:
                    self._push(heap, files.backward(group, low, high), stream, -rank, legacy, sign=-1)
        items, position, examined = [], None, 0
        while heap:
            if examined and (len(items) >= limit or budget.exhausted):
                break
            _, rank, legacy, stream, ts, line, source = heapq.heappop(heap)
            examined += 1
            position = _Before(ts=ts, stream=stream)
            if (entry := self._match(flt, line, stats)) is not None:
                items.append(project(entry_id(stream, ts), entry))
            self._push(heap, source, stream, rank, legacy, sign=-1)
        more = bool(heap)
        partial = more and len(items) < limit
        return Page(
            items=items,
            next_cursor=_encode_token(position.model_dump_json()) if more else None,
            tail_cursor=tail,
            partial=partial,
            searched_to=format_ts(position.ts) if partial else None,
            skipped=stats.skipped,
        )

    def tail_cursor(self, flt: LogFilter) -> str:
        """Watermark of every stream as of now; streams without data start from the beginning."""
        stats = Stats(Budget())
        watermarks = {}
        for stream, directory in self._streams(flt):
            files = _StreamFiles(directory, stats)
            newest_first = (files.last_ts(s.stem) for s in reversed(list_segments(directory)) if not s.legacy)
            if last := next((ts for ts in newest_first if ts is not None), None):
                watermarks[stream] = last
        return _encode_token(_After(streams=watermarks).model_dump_json())

    def tail(self, flt: LogFilter, *, after: str, limit: int, budget: Budget) -> Page:
        """Entries written since ``after``, newest first, without gaps when more arrive than ``limit``."""
        watermarks = dict(_parse_cursor(_After, after).streams)
        stats = Stats(budget)
        heap: list = []
        for rank, (stream, directory) in enumerate(self._streams(flt)):
            live = [s for s in list_segments(directory) if not s.legacy]
            if live:
                source = _StreamFiles(directory, stats).forward(live, watermarks.get(stream, 0))
                self._push(heap, source, stream, rank, False, sign=1)
        items, examined = [], 0
        while heap:
            if examined and (len(items) >= limit or budget.exhausted):
                break
            _, rank, legacy, stream, ts, line, source = heapq.heappop(heap)
            examined += 1
            watermarks[stream] = ts
            if (entry := self._match(flt, line, stats)) is not None:
                items.append(preview(entry_id(stream, ts), entry))
            self._push(heap, source, stream, rank, legacy, sign=1)
        return Page(
            items=items[::-1],
            tail_cursor=_encode_token(_After(streams=watermarks).model_dump_json()),
            partial=bool(heap),
            skipped=stats.skipped,
        )

    def get(self, identifier: str) -> dict[str, Any] | None:
        try:
            section, kind, ts = _decode_token(identifier).split("/")
            flt = LogFilter((Section(section),), (Kind(kind),), start_us=int(ts), end_us=int(ts))
        except ValueError:
            return None
        found = self.search(flt, limit=1, budget=Budget(), project=full).items
        return found[0] if found else None

    def latest(self, flt: LogFilter) -> dict[str, Any] | None:
        found = self.search(flt, limit=1, budget=Budget(), project=full).items
        return found[0] if found else None

    def _streams(self, flt: LogFilter) -> list[tuple[str, Path]]:
        return sorted(
            (_stream_key(section, kind), stream_dir(self.root, section, kind))
            for section in flt.sections
            for kind in flt.kinds
        )

    @staticmethod
    def _push(heap: list, source: Iterator, stream: str, rank: int, legacy: bool, *, sign: int) -> None:
        if (item := next(source, None)) is not None:
            ts, line = item
            heapq.heappush(heap, (sign * ts, rank, legacy, stream, ts, line, source))

    @staticmethod
    def _match(flt: LogFilter, line: bytes, stats: Stats) -> dict[str, Any] | None:
        if not flt.prefilter(line):
            return None
        try:
            entry = json.loads(line)
        except ValueError:
            stats.skipped += 1
            return None
        return entry if flt.matches(entry) else None
