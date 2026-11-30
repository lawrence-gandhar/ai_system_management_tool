"""Moves rows of the former ``audit_logs`` table into sealed audit segments, and reads them back.

Rows are written verbatim: no redaction, truncation or dropping, verified before and after publishing.
"""

import gzip
import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.types import as_utc
from app.logstore.schema import VERSION, audit_level, audit_message, encode, format_ts, line_ts, to_us
from app.logstore.sections import Kind, Section, section_for_action
from app.logstore.segments import (
    INDEX,
    SEALED,
    ensure_dir,
    fsync_dir,
    list_segments,
    open_read,
    segment_path,
    stream_dir,
    write_sealed,
)

STEM = "legacy0006"
STAGING = ".import-0006"
_SEGMENT_ROWS = 5000
_COLUMNS = ("id", "ts", "actor_id", "action", "target_type", "target_id", "details", "client_ip")


class LegacyExportError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExportReport:
    rows: int
    older_than_cutoff: int


def _canonical(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **{name: row[name] for name in _COLUMNS},
        "ts": format_ts(to_us(row["ts"])),
        "actor_id": str(uuid.UUID(str(row["actor_id"]))) if row["actor_id"] else None,
    }


def _digest(row: Mapping[str, Any]) -> bytes:
    return hashlib.sha256(json.dumps(_canonical(row), sort_keys=True, default=str).encode()).digest()


def _line(row: Mapping[str, Any], ts_us: int) -> bytes:
    original = _canonical(row)
    body = {
        "v": VERSION,
        "section": section_for_action(row["action"]).value,
        "kind": Kind.AUDIT.value,
        "level": audit_level(row["action"]).value,
        "message": audit_message(row["action"], row["details"]),
        "source": "migration",
        "legacy_id": row["id"],
        "legacy_ts": original["ts"] if original["ts"] != format_ts(ts_us) else None,
        "actor_id": original["actor_id"],
        "action": row["action"],
        "target_type": row["target_type"],
        "target_id": row["target_id"],
        "ip": row["client_ip"],
    }
    body = {k: v for k, v in body.items() if v is not None}
    line = encode({**body, "details": row["details"]}, ts_us)
    if b'"truncated":true' in line and json.loads(line).get("truncated"):
        raise LegacyExportError(f"audit row {row['id']} is larger than a log entry may be")
    return line


def _row(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": entry["legacy_id"],
        "ts": datetime.fromisoformat(entry.get("legacy_ts") or entry["ts"]),
        "actor_id": uuid.UUID(entry["actor_id"]) if entry.get("actor_id") else None,
        "action": entry["action"],
        "target_type": entry.get("target_type"),
        "target_id": entry.get("target_id"),
        "details": entry["details"],
        "client_ip": entry.get("ip"),
    }


def _legacy_files(root: Path) -> Iterator[tuple[Path, str]]:
    for section in Section:
        directory = stream_dir(root, section, Kind.AUDIT)
        for segment in list_segments(directory):
            if segment.stem.startswith(STEM) and segment.sealed:
                yield directory, segment.stem


def read_rows(root: Path) -> Iterator[dict[str, Any]]:
    """Every exported row; any unreadable data raises instead of being skipped."""
    for directory, stem in _legacy_files(root):
        with open_read(segment_path(directory, stem, SEALED)) as raw, gzip.open(raw) as handle:
            for line in handle:
                if line_ts(line) is None:
                    raise LegacyExportError(f"unreadable line in {directory / stem}")
                yield _row(json.loads(line))


def _verify(root: Path, expected: Mapping[int, bytes]) -> None:
    found: set[int] = set()
    for row in read_rows(root):
        if row["id"] in found or expected.get(row["id"]) != _digest(row):
            raise LegacyExportError(f"exported audit row {row['id']} differs from the database")
        found.add(row["id"])
    if len(found) != len(expected):
        raise LegacyExportError(f"exported {len(found)} audit rows, expected {len(expected)}")


class _Stager:
    def __init__(self, root: Path):
        self._root = root
        self._buffers: dict[Section, list[bytes]] = {}
        self._last: dict[Section, int] = {}
        self._segments: dict[Section, int] = {}

    def add(self, row: Mapping[str, Any]) -> None:
        section = section_for_action(row["action"])
        ts_us = max(to_us(row["ts"]), self._last.get(section, -1) + 1)
        self._last[section] = ts_us
        buffer = self._buffers.setdefault(section, [])
        buffer.append(_line(row, ts_us))
        if len(buffer) >= _SEGMENT_ROWS:
            self.flush(section)

    def flush(self, section: Section) -> None:
        if lines := self._buffers.pop(section, None):
            directory = stream_dir(self._root, section, Kind.AUDIT)
            ensure_dir(directory)
            self._segments[section] = self._segments.get(section, 0) + 1
            write_sealed(directory, f"{STEM}-{self._segments[section]:04d}", lines)

    def close(self) -> None:
        for section in list(self._buffers):
            self.flush(section)


def _publish(staging: Path, root: Path) -> None:
    for directory, stem in list(_legacy_files(root)):
        for suffix in (SEALED, INDEX):
            segment_path(directory, stem, suffix).unlink(missing_ok=True)
    for source, stem in list(_legacy_files(staging)):
        target = root / source.relative_to(staging)
        ensure_dir(target)
        for suffix in (INDEX, SEALED):
            os.replace(segment_path(source, stem, suffix), segment_path(target, stem, suffix))
        fsync_dir(target)


def export_rows(rows: Iterable[Mapping[str, Any]], root: Path, cutoff: datetime) -> ExportReport:
    """Export ``rows`` (ordered by time) into ``root``. Safe to repeat after an interrupted run."""
    staging = root / STAGING
    shutil.rmtree(staging, ignore_errors=True)
    ensure_dir(staging)
    stager = _Stager(staging)
    expected: dict[int, bytes] = {}
    older = 0
    for row in rows:
        row = {**row, "ts": as_utc(row["ts"])}
        expected[row["id"]] = _digest(row)
        older += row["ts"] < cutoff
        stager.add(row)
    stager.close()
    _verify(staging, expected)
    if missing := {row["id"] for row in read_rows(root)} - expected.keys():
        raise LegacyExportError(
            f"an earlier export in {root} holds {len(missing)} rows that are no longer in the table; "
            "move those legacy0006-* files aside before retrying"
        )
    _publish(staging, root)
    _verify(root, expected)
    shutil.rmtree(staging)
    return ExportReport(len(expected), older)
