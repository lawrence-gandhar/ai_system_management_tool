import atexit
import logging
import queue
import sys
import threading
import traceback
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from app.logstore.context import request_context
from app.logstore.schema import Record, build_record, encode, from_us
from app.logstore.sections import Kind, Level, Section, section_for_module
from app.logstore.segments import stream_dir
from app.logstore.writer import StreamWriter, WriteFailed

APP_LOGGERS = ("app", "portal_ui", "voice_ollama", "voice_tts", "voice_stt", "voice_plugin_sdk")
_BATCH = 500
_RETRY_LIMIT = 1000
_STOP = object()
_STANDARD_ATTRS = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "taskName",
    "color_message",
    "section",
    "request_id",
    "source",
}


@dataclass(frozen=True)
class Health:
    healthy: bool
    failures: int
    dropped: int
    pending: int
    last_error: str | None


class LogPipeline:
    """Routes records to stream writers: audit synchronously, everything else through a bounded queue."""

    def __init__(self, root: Path, max_bytes: int, queue_size: int):
        self.root = root
        self._max_bytes = max_bytes
        self._writers: dict[tuple[Section, Kind], StreamWriter] = {}
        self._writers_lock = threading.Lock()
        self._retry: deque[Record] = deque(maxlen=_RETRY_LIMIT)
        self._retry_lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue(maxsize=queue_size)
        self._failures = 0
        self._dropped = 0
        self._errors: dict[tuple[Section, Kind], str] = {}
        self._closed = False
        self._worker = threading.Thread(target=self._drain, name="log-writer", daemon=True)
        self._worker.start()

    def writer(self, section: Section, kind: Kind) -> StreamWriter:
        with self._writers_lock:
            if (section, kind) not in self._writers:
                self._writers[section, kind] = StreamWriter(
                    stream_dir(self.root, section, kind), self._max_bytes, fsync=kind is Kind.AUDIT
                )
            return self._writers[section, kind]

    def ensure_writable(self, records: Iterable[Record]) -> None:
        for section, kind in {(r.section, r.kind) for r in records}:
            self.writer(section, kind).ensure_writable()

    def write_now(self, records: Iterable[Record]) -> None:
        """Durably write records; failures are reported to stderr and retried, never raised."""
        with self._retry_lock:
            batch = [*self._retry, *records]
            self._retry.clear()
            for record in self._write(batch):
                self._retry.append(record)
                _stderr(f"log entry pending retry: {encode(record.body, record.ts_us).decode()}")

    def submit(self, record: Record) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(record)
        except queue.Full:
            self._dropped += 1

    def flush(self, timeout: float = 5) -> bool:
        with self._queue.all_tasks_done:
            return self._queue.all_tasks_done.wait_for(lambda: not self._queue.unfinished_tasks, timeout)

    def close(self, timeout: float = 5) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._queue.put(_STOP, timeout=timeout)
        except queue.Full:
            _stderr("log queue did not drain before shutdown")
        self._worker.join(timeout)
        if self._retry:
            self.write_now(())

    def health(self) -> Health:
        return Health(
            healthy=not self._errors and not self._retry,
            failures=self._failures,
            dropped=self._dropped,
            pending=len(self._retry),
            last_error=next(iter(self._errors.values()), None),
        )

    def _write(self, records: list[Record]) -> list[Record]:
        streams: dict[tuple[Section, Kind], list[Record]] = {}
        for record in records:
            streams.setdefault((record.section, record.kind), []).append(record)
        unwritten: list[Record] = []
        for (section, kind), batch in streams.items():
            try:
                self.writer(section, kind).append(batch)
                self._errors.pop((section, kind), None)
            except WriteFailed as exc:
                self._failures += 1
                self._errors[section, kind] = f"{section}/{kind}: {exc}"
                _stderr(self._errors[section, kind])
                unwritten += batch[exc.written :]
        return unwritten

    def _drain(self) -> None:
        while True:
            try:
                items = [self._queue.get(timeout=1)]
            except queue.Empty:
                if self._retry:
                    self.write_now(())
                continue
            while len(items) < _BATCH:
                try:
                    items.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            try:
                self._dropped += len(self._write([item for item in items if item is not _STOP]))
            except Exception:
                _stderr(traceback.format_exc())
            finally:
                for _ in items:
                    self._queue.task_done()
            if _STOP in items:
                return


def _stderr(message: str) -> None:
    print(f"[logstore] {message.rstrip()}", file=sys.__stderr__, flush=True)


def _level(levelno: int) -> Level:
    for threshold, level in (
        (logging.CRITICAL, Level.CRITICAL),
        (logging.ERROR, Level.ERROR),
        (logging.WARNING, Level.WARNING),
        (logging.INFO, Level.INFO),
    ):
        if levelno >= threshold:
            return level
    return Level.DEBUG


class LogStoreHandler(logging.Handler):
    """Turns standard library log records into ``app`` entries of the owning section."""

    def __init__(self, pipeline: LogPipeline, level: str):
        super().__init__(level)
        self._pipeline = pipeline

    def emit(self, record: logging.LogRecord) -> None:
        try:
            attributes = record.__dict__
            context = request_context.get()
            details = {k: v for k, v in attributes.items() if k not in _STANDARD_ATTRS}
            self._pipeline.submit(
                build_record(
                    Section(attributes.get("section") or section_for_module(record.name)),
                    Kind.APP,
                    _level(record.levelno),
                    record.getMessage(),
                    ts=from_us(int(record.created * 1_000_000)),
                    request_id=attributes.get("request_id") or context.request_id,
                    source=attributes.get("source") or context.source,
                    logger=record.name,
                    exception="".join(traceback.format_exception(*record.exc_info)) if record.exc_info else None,
                    details=details or None,
                )
            )
        except Exception:
            self.handleError(record)


_pipeline: LogPipeline | None = None
_handler: LogStoreHandler | None = None


def configure_logging(root: Path, *, level: str, max_bytes: int, queue_size: int) -> LogPipeline:
    """Install the process-wide pipeline, replacing any previous one."""
    global _pipeline, _handler
    shutdown_logging()
    _pipeline = LogPipeline(root, max_bytes, queue_size)
    _handler = LogStoreHandler(_pipeline, level)
    logging.getLogger().addHandler(_handler)
    server = logging.getLogger("uvicorn")
    if not server.propagate:
        server.addHandler(_handler)
    for name in APP_LOGGERS:
        logging.getLogger(name).setLevel(level)
    return _pipeline


def shutdown_logging() -> None:
    global _pipeline, _handler
    if _handler is not None:
        for name in (None, "uvicorn"):
            logging.getLogger(name).removeHandler(_handler)
    if _pipeline is not None:
        _pipeline.close()
    _pipeline = _handler = None


def get_pipeline() -> LogPipeline:
    if _pipeline is None:
        raise RuntimeError("logging is not configured; call configure_logging() first")
    return _pipeline


atexit.register(shutdown_logging)
