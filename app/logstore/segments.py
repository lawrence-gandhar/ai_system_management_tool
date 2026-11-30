"""On-disk layout: ``<root>/<section>/<kind>/<stem>.jsonl[.gz]`` plus a block index for compressed segments."""

import gzip
import json
import os
import re
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import BinaryIO

from app.logstore.schema import MAX_LINE_BYTES, VERSION, line_ts
from app.logstore.sections import Kind, Section

PLAIN = ".jsonl"
SEALED = ".jsonl.gz"
INDEX = ".idx.json"
TMP = ".tmp"
LOCK_FILE = ".lock"
MAINTENANCE_LOCK_FILE = ".maintenance.lock"
LEGACY_PREFIX = "legacy"
BLOCK_BYTES = 128 * 1024
READ_BYTES = 64 * 1024
DIR_MODE = 0o700
FILE_MODE = 0o600

_NAME = re.compile(r"^((?:\d{8}|legacy\d{4})-\d{4,})\.jsonl(\.gz)?$")


@dataclass(frozen=True)
class Segment:
    stem: str
    plain: bool
    sealed: bool

    @property
    def legacy(self) -> bool:
        return self.stem.startswith(LEGACY_PREFIX)

    @property
    def day(self) -> str:
        return self.stem.partition("-")[0]

    @property
    def sequence(self) -> int:
        return int(self.stem.partition("-")[2])


@dataclass(frozen=True)
class Block:
    offset: int
    length: int
    min_ts: int
    max_ts: int


@dataclass(frozen=True)
class Index:
    count: int
    blocks: tuple[Block, ...]
    complete: bool = True

    @property
    def min_ts(self) -> int:
        return min((b.min_ts for b in self.blocks), default=0)

    @property
    def max_ts(self) -> int:
        return max((b.max_ts for b in self.blocks), default=0)


def stream_dir(root: Path, section: Section, kind: Kind) -> Path:
    return root / section.value / kind.value


def segment_path(directory: Path, stem: str, suffix: str) -> Path:
    return directory / f"{stem}{suffix}"


def ensure_dir(path: Path) -> None:
    missing = [p for p in (path, *path.parents) if not p.exists()]
    for directory in reversed(missing):
        directory.mkdir(mode=DIR_MODE, exist_ok=True)


def open_private(path: Path, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, FILE_MODE)


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def list_segments(directory: Path) -> list[Segment]:
    """Segments of one stream, oldest first. Symlinks and unknown files are ignored."""
    found: dict[str, set[bool]] = {}
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if (match := _NAME.match(entry.name)) and entry.is_file(follow_symlinks=False):
                    found.setdefault(match[1], set()).add(bool(match[2]))
    except FileNotFoundError:
        return []
    segments = [Segment(stem, False in forms, True in forms) for stem, forms in found.items()]
    return sorted(segments, key=lambda s: (s.legacy, s.day, s.sequence))


@contextmanager
def open_read(path: Path) -> Iterator[BinaryIO]:
    with os.fdopen(open_private(path, os.O_RDONLY), "rb") as handle:
        yield handle


def read_lines(handle: BinaryIO, *, keep_partial: bool = True) -> Iterator[bytes]:
    """Yield newline-terminated lines forward, discarding oversized ones, in bounded memory.

    ``keep_partial`` decides whether an unterminated final line is completed or withheld.
    """
    skipping = False
    while line := handle.readline(MAX_LINE_BYTES + 1):
        terminated = line.endswith(b"\n")
        if not skipping and (terminated or (keep_partial and len(line) <= MAX_LINE_BYTES)):
            yield line if terminated else line + b"\n"
        skipping = not terminated and (skipping or len(line) > MAX_LINE_BYTES)


def _block(offset: int, length: int, lines: Iterable[bytes], fallback: int) -> tuple[Block, int]:
    stamps = [ts for line in lines if (ts := line_ts(line)) is not None]
    return Block(offset, length, min(stamps, default=fallback), max(stamps, default=fallback)), len(stamps)


def write_index(directory: Path, stem: str, index: Index) -> None:
    payload = {"v": VERSION, "count": index.count, "blocks": [astuple(b) for b in index.blocks]}
    _write_atomic(segment_path(directory, stem, INDEX), json.dumps(payload).encode())


def _write_atomic(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + TMP)
    with os.fdopen(open_private(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def write_sealed(directory: Path, stem: str, lines: Iterable[bytes]) -> Index:
    """Compress lines into independent gzip members and publish index then data atomically."""
    target = segment_path(directory, stem, SEALED)
    temporary = target.with_name(target.name + TMP)
    blocks: list[Block] = []
    count, offset, size, pending = 0, 0, 0, []
    with os.fdopen(open_private(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "wb") as out:

        def flush() -> None:
            nonlocal count, offset, size
            member = gzip.compress(b"".join(pending), mtime=0)
            block, stamped = _block(offset, len(member), pending, blocks[-1].max_ts if blocks else 0)
            out.write(member)
            blocks.append(block)
            count, offset, size = count + stamped, offset + len(member), 0
            pending.clear()

        for line in lines:
            pending.append(line)
            size += len(line)
            if size >= BLOCK_BYTES:
                flush()
        if pending:
            flush()
        out.flush()
        os.fsync(out.fileno())
    index = Index(count, tuple(blocks))
    write_index(directory, stem, index)
    os.replace(temporary, target)
    fsync_dir(directory)
    return index


def load_index(directory: Path, stem: str) -> Index | None:
    try:
        with open_read(segment_path(directory, stem, INDEX)) as handle:
            payload = json.load(handle)
        if payload["v"] != VERSION:
            return None
        index = Index(int(payload["count"]), tuple(Block(*map(int, b)) for b in payload["blocks"]))
        end = index.blocks[-1].offset + index.blocks[-1].length if index.blocks else 0
        return index if end == segment_path(directory, stem, SEALED).stat().st_size else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def rebuild_index(path: Path) -> Index:
    """Recover block boundaries by decompressing members one at a time; stops at the first corrupt member."""
    blocks: list[Block] = []
    count, offset, complete = 0, 0, True
    with open_read(path) as handle:
        buffer = b""
        while True:
            decoder = zlib.decompressobj(wbits=31)
            parts, consumed = [], 0
            while not decoder.eof:
                buffer = buffer or handle.read(READ_BYTES)
                if not buffer:
                    break
                try:
                    parts.append(decoder.decompress(buffer))
                except zlib.error:
                    break
                consumed += len(buffer) - len(decoder.unused_data)
                buffer = decoder.unused_data
            if not decoder.eof:
                complete = not consumed and not buffer
                break
            block, stamped = _block(offset, consumed, b"".join(parts).split(b"\n"), blocks[-1].max_ts if blocks else 0)
            blocks.append(block)
            count, offset = count + stamped, offset + consumed
    return Index(count, tuple(blocks), complete)


def sealed_index(directory: Path, stem: str) -> Index:
    return load_index(directory, stem) or rebuild_index(segment_path(directory, stem, SEALED))


def read_block(handle: BinaryIO, block: Block) -> bytes:
    handle.seek(block.offset)
    return gzip.decompress(handle.read(block.length))
