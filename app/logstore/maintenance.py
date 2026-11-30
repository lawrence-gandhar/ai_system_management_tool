from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

from app.core.types import utcnow
from app.logstore.schema import to_us
from app.logstore.sections import Kind, Section
from app.logstore.segments import (
    INDEX,
    LOCK_FILE,
    MAINTENANCE_LOCK_FILE,
    PLAIN,
    SEALED,
    TMP,
    Segment,
    list_segments,
    load_index,
    open_read,
    read_lines,
    rebuild_index,
    segment_path,
    stream_dir,
    write_index,
    write_sealed,
)
from app.logstore.writer import file_lock


class Maintenance:
    """Compresses closed segments and deletes those past retention. One runner per stream at a time."""

    def __init__(self, root: Path, retention_days: Mapping[Kind, int]):
        self._root = root
        self._retention = retention_days

    def run_once(self, now: datetime | None = None) -> None:
        now = now or utcnow()
        failures: list[Exception] = []
        for section in Section:
            for kind in Kind:
                directory = stream_dir(self._root, section, kind)
                if not directory.is_dir():
                    continue
                try:
                    with file_lock(directory / MAINTENANCE_LOCK_FILE, blocking=False) as held:
                        if held is not None:
                            self._maintain(directory, to_us(now - timedelta(days=self._retention[kind])), now)
                except OSError as exc:
                    failures.append(exc)
        if failures:
            raise ExceptionGroup("log maintenance failed", failures)

    def _maintain(self, directory: Path, cutoff: int, now: datetime) -> None:
        for leftover in directory.glob(f"*{TMP}"):
            leftover.unlink(missing_ok=True)
        for segment in self._closed(directory, now):
            self._seal(directory, segment)
        for segment in list_segments(directory):
            if segment.sealed and not segment.plain:
                self._expire(directory, segment, cutoff)
        stems = {s.stem for s in list_segments(directory)}
        for index in directory.glob(f"*{INDEX}"):
            if index.name.removesuffix(INDEX) not in stems:
                index.unlink(missing_ok=True)

    def _closed(self, directory: Path, now: datetime) -> list[Segment]:
        """Plain segments no writer can select again: all but the newest, and the newest once its day passed."""
        with file_lock(directory / LOCK_FILE):
            live = [s for s in list_segments(directory) if not s.legacy]
        if live and live[-1].day >= now.strftime("%Y%m%d"):
            live = live[:-1]
        return [s for s in live if s.plain]

    def _seal(self, directory: Path, segment: Segment) -> None:
        source = segment_path(directory, segment.stem, PLAIN)
        if not segment.sealed and source.stat().st_size:
            with open_read(source) as handle:
                write_sealed(directory, segment.stem, read_lines(handle))
        source.unlink()

    def _expire(self, directory: Path, segment: Segment, cutoff: int) -> None:
        index = load_index(directory, segment.stem)
        if index is None:
            index = rebuild_index(segment_path(directory, segment.stem, SEALED))
            if not index.complete or not index.blocks:
                return
            write_index(directory, segment.stem, index)
        if index.max_ts and index.max_ts < cutoff:
            segment_path(directory, segment.stem, SEALED).unlink(missing_ok=True)
            segment_path(directory, segment.stem, INDEX).unlink(missing_ok=True)
