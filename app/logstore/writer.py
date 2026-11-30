import fcntl
import os
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app.core.types import utcnow
from app.logstore.schema import MAX_LINE_BYTES, Record, encode, from_us, line_ts
from app.logstore.segments import (
    LOCK_FILE,
    PLAIN,
    READ_BYTES,
    Segment,
    ensure_dir,
    fsync_dir,
    list_segments,
    open_private,
    sealed_index,
    segment_path,
)


class WriteFailed(OSError):
    def __init__(self, written: int, cause: OSError):
        super().__init__(f"log write failed: {cause}")
        self.written = written


@contextmanager
def file_lock(path: Path, *, blocking: bool = True) -> Iterator[int | None]:
    """Hold an exclusive ``flock``; yields ``None`` when non-blocking and already held."""
    fd = open_private(path, os.O_RDWR | os.O_CREAT)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield fd
    finally:
        os.close(fd)


def last_line_ts(fd: int, size: int) -> int | None:
    window = READ_BYTES
    while size:
        start = max(0, size - window)
        lines = os.pread(fd, size - start, start).split(b"\n")
        for line in reversed(lines[1 if start else 0 : -1]):
            if (ts := line_ts(line)) is not None:
                return ts
        if not start or window > 4 * MAX_LINE_BYTES:
            return None
        window *= 2
    return None


class StreamWriter:
    """Appends to one stream. Safe across threads and processes; files are never renamed while active."""

    def __init__(
        self,
        directory: Path,
        max_bytes: int,
        *,
        fsync: bool,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.directory = directory
        self._max_bytes = max_bytes
        self._fsync = fsync
        self._clock = clock
        self._lock = threading.Lock()

    @contextmanager
    def _locked(self) -> Iterator[int]:
        with self._lock:
            ensure_dir(self.directory)
            with file_lock(self.directory / LOCK_FILE) as fd:
                yield fd

    def _live(self) -> list[Segment]:
        return [s for s in list_segments(self.directory) if not s.legacy]

    def _written_ts(self, live: list[Segment]) -> int:
        """Latest timestamp on disk, so ordering holds even if the lock file lags behind or is lost."""
        for segment in reversed(live):
            if segment.plain:
                with _opened(segment_path(self.directory, segment.stem, PLAIN), os.O_RDONLY) as fd:
                    ts = last_line_ts(fd, os.fstat(fd).st_size)
            else:
                ts = sealed_index(self.directory, segment.stem).max_ts or None
            if ts is not None:
                return ts
        return 0

    def ensure_writable(self) -> None:
        with self._locked():
            live = self._live()
            newest = live[-1] if live else None
            if newest and newest.plain:
                os.close(open_private(segment_path(self.directory, newest.stem, PLAIN), os.O_WRONLY))
            if not os.access(self.directory, os.W_OK):
                raise PermissionError(f"log directory is not writable: {self.directory}")
            if os.statvfs(self.directory).f_bavail == 0:
                raise OSError(f"no free space for logs in {self.directory}")

    def append(self, records: Sequence[Record]) -> None:
        written = 0
        try:
            with self._locked() as lock_fd:
                live = self._live()
                newest = live[-1] if live else None
                last = max(_stored_ts(lock_fd), self._written_ts(live))
                size = 0
                if newest and newest.plain:
                    size = segment_path(self.directory, newest.stem, PLAIN).stat().st_size
                lines = []
                for record in records:
                    last = max(record.ts_us, last + 1)
                    lines.append(encode(record.body, last))
                day = max(self._clock(), from_us(last)).strftime("%Y%m%d")
                while written < len(lines):
                    reuse = newest and newest.plain and newest.day >= day and size < self._max_bytes
                    if reuse and size and size + len(lines[written]) > self._max_bytes:
                        reuse = False
                    if not reuse:
                        newest, size = self._next_segment(newest, day), 0
                    chunk = [lines[written]]
                    total = len(chunk[0])
                    for line in lines[written + 1 :]:
                        if size + total + len(line) > self._max_bytes:
                            break
                        chunk.append(line)
                        total += len(line)
                    size = self._write(newest, b"".join(chunk), created=not reuse)
                    written += len(chunk)
                    stamp = str(last).encode()
                    os.pwrite(lock_fd, stamp, 0)
                    os.ftruncate(lock_fd, len(stamp))
        except OSError as exc:
            raise WriteFailed(written, exc) from exc

    def _next_segment(self, newest: Segment | None, day: str) -> Segment:
        if newest and newest.day >= day:
            day, sequence = newest.day, newest.sequence + 1
        else:
            sequence = 1
        return Segment(f"{day}-{sequence:04d}", plain=True, sealed=False)

    def _write(self, segment: Segment, data: bytes, *, created: bool) -> int:
        path = segment_path(self.directory, segment.stem, PLAIN)
        with _opened(path, os.O_RDWR | os.O_APPEND | os.O_CREAT) as fd:
            before = os.fstat(fd).st_size
            if before and os.pread(fd, 1, before - 1) != b"\n":
                data = b"\n" + data
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view) :]
                if self._fsync:
                    os.fsync(fd)
            except OSError:
                os.ftruncate(fd, before)
                raise
        if created and self._fsync:
            fsync_dir(self.directory)
        return before + len(data)


def _stored_ts(fd: int) -> int:
    raw = os.pread(fd, 32, 0)
    return int(raw) if raw.isdigit() else 0


@contextmanager
def _opened(path: Path, flags: int) -> Iterator[int]:
    fd = open_private(path, flags)
    try:
        yield fd
    finally:
        os.close(fd)
