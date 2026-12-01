import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import anyio.to_thread
import psutil
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from voice_plugin_sdk import LoadedModelInfo, RuntimeProbe

from app.core.config import Settings
from app.core.types import as_utc, utcnow
from app.db.models import RequestLog
from app.logstore.sections import Kind, Section
from app.modules.audit import service as audit
from app.modules.logs.service import LogService, build_filter
from app.modules.system.metrics import HostMetrics
from app.runtime.registry import Runtimes

log = logging.getLogger(__name__)

HISTORY_STEP_S = 60
HISTORY_POINTS = 1440
PROCESS_NAMES = ("ollama", "llama-server")
TARGET_TYPE = "ollama"
LIFECYCLE_ACTIONS = ("ollama.online", "ollama.offline")


def human(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    seconds = int(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{v}{u}" for v, u in ((days, "d"), (hours, "h"), (minutes, "m")) if v]
    return " ".join(parts + [f"{secs}s"]) if secs or not parts else " ".join(parts)


def gib(value: int) -> str:
    return f"{value / 2**30:.2f} GiB"


@dataclass
class LoadedState:
    info: LoadedModelInfo
    first_seen: datetime


@dataclass
class TaskState:
    task: str
    online: bool | None = None
    since: datetime | None = None
    online_since: datetime | None = None
    offline_since: datetime | None = None
    last_online_at: datetime | None = None
    failures: int = 0
    announced_offline: bool = False
    last_error: str | None = None
    version: str | None = None
    latency_ms: float | None = None
    checked_at: datetime | None = None
    process: dict[str, Any] | None = None
    loaded: dict[str, LoadedState] = field(default_factory=dict)
    last_request_at: datetime | None = None
    model_last_used: dict[str, datetime] = field(default_factory=dict)
    idle_announced: bool = False
    memory_level: str | None = None
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_POINTS))
    history_at: datetime | None = None


class RuntimeMonitor:
    def __init__(
        self,
        sessionmaker: async_sessionmaker,
        runtimes: Runtimes,
        host_metrics: HostMetrics,
        settings: Settings,
        logs: LogService,
    ):
        self._sessionmaker = sessionmaker
        self._runtimes = runtimes
        self._host = host_metrics
        self._settings = settings
        self._logs = logs
        self._states: dict[str, TaskState] = {}
        self._worker: asyncio.Task | None = None

    def start(self) -> None:
        if self._settings.runtime_monitor_enabled and self._worker is None:
            self._worker = asyncio.create_task(self._loop(), name="runtime-monitor")

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None

    def state(self, task: str) -> TaskState | None:
        return self._states.get(task)

    def states(self) -> list[TaskState]:
        return list(self._states.values())

    def is_offline(self, task: str) -> bool:
        state = self._states.get(task)
        return state is not None and state.online is False and state.failures >= self._settings.runtime_offline_after

    def offline_message(self, task: str) -> str:
        return (
            f"The {task.upper()} service (Ollama) is offline right now. "
            "The administrators have been notified. Please try again shortly."
        )

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("runtime monitor poll failed")
            await asyncio.sleep(self._settings.runtime_monitor_interval_s)

    async def poll_once(self) -> None:
        for task in sorted(self._runtimes.available_tasks()):
            runtime = self._runtimes.for_task(task)
            try:
                probe = await runtime.probe()
            except Exception as exc:
                probe = RuntimeProbe(online=False, error=f"{type(exc).__name__}: {exc}")
            if probe is not None:
                await self._observe(self._states.setdefault(task, TaskState(task)), probe)

    async def _observe(self, state: TaskState, probe: RuntimeProbe) -> None:
        now = utcnow()
        process = await anyio.to_thread.run_sync(_process_info) if probe.online else None
        memory = (await self._host.snapshot()).memory
        events: list[tuple[str, dict[str, Any]]] = []
        async with self._sessionmaker() as session:
            if state.online is None:
                await self._recover(state)
                events.append(self._started_event(state, probe))
            await self._refresh_usage(session, state, probe)
            if probe.online:
                events += self._on_online(state, probe, process, now)
            else:
                events += self._on_offline(state, probe, now)
            events += self._memory_events(state, memory, now)
            snapshot = self._memory_dict(memory, state, process)
            for action, details in events:
                details["memory"] = snapshot
                audit.record(session, None, action, target_type=TARGET_TYPE, target_id=state.task, details=details)
            if events:
                await session.commit()
        state.checked_at, state.latency_ms = now, probe.latency_ms
        if probe.online:
            state.process = process
        self._append_history(state, probe, memory, process, now)

    async def _recover(self, state: TaskState) -> None:
        last = await self._logs.latest(
            build_filter(
                sections=[Section.OLLAMA],
                kinds=[Kind.AUDIT],
                target_type=TARGET_TYPE,
                target_id=state.task,
                action=",".join(LIFECYCLE_ACTIONS),
            )
        )
        if last is not None and last["action"] == "ollama.offline":
            state.offline_since = as_utc(
                datetime.fromisoformat(last.get("details", {}).get("offline_since") or last["ts"])
            )
            state.failures = self._settings.runtime_offline_after
            state.announced_offline = True

    def _started_event(self, state: TaskState, probe: RuntimeProbe) -> tuple[str, dict[str, Any]]:
        previous = "offline" if state.announced_offline else "online or unknown"
        status = "reachable" if probe.online else f"unreachable ({probe.error})"
        return "ollama.monitor_started", {
            "description": (
                f"The portal started monitoring the {state.task.upper()} runtime. It is {status}. "
                f"Last recorded state before this start: {previous}. Events between the previous shutdown of the "
                "portal and now were not observed."
            ),
            "reachable": probe.online,
            "previous_state": previous,
        }

    async def _refresh_usage(self, session, state: TaskState, probe: RuntimeProbe) -> None:
        # Services sharing one runtime server (chat and embeddings on Ollama) all count as use of it.
        services = self._runtimes.sharing_provider(state.task)
        last = await session.scalar(select(func.max(RequestLog.ts)).where(RequestLog.service.in_(services)))
        state.last_request_at = as_utc(last) if last else None
        names = [m.name for m in probe.loaded]
        if names:
            rows = await session.execute(
                select(RequestLog.model_name, func.max(RequestLog.ts))
                .where(RequestLog.service.in_(services), RequestLog.model_name.in_(names))
                .group_by(RequestLog.model_name)
            )
            state.model_last_used = {name: as_utc(ts) for name, ts in rows}

    def idle_seconds(self, state: TaskState, now: datetime | None = None) -> float | None:
        now = now or utcnow()
        reference = [t for t in (state.last_request_at, *(s.first_seen for s in state.loaded.values())) if t]
        return (now - max(reference)).total_seconds() if reference and state.loaded else None

    def model_idle_seconds(self, state: TaskState, name: str, now: datetime | None = None) -> float | None:
        now = now or utcnow()
        loaded = state.loaded.get(name)
        used = state.model_last_used.get(name)
        reference = [t for t in (used, loaded.first_seen if loaded else None) if t]
        return (now - max(reference)).total_seconds() if reference else None

    def _on_online(self, state, probe: RuntimeProbe, process, now) -> list[tuple[str, dict[str, Any]]]:
        events: list[tuple[str, dict[str, Any]]] = []
        task = state.task.upper()
        if state.announced_offline or state.online is False:
            down_for = (now - state.offline_since).total_seconds() if state.offline_since else None
            since_text = state.offline_since.isoformat() if state.offline_since else "unknown"
            events.append(
                (
                    "ollama.online",
                    {
                        "description": (
                            f"The {task} runtime (Ollama {probe.version}) is reachable again. It was offline for "
                            f"{human(down_for)} (since {since_text}) "
                            f"after {state.failures} failed health checks. Last error: {state.last_error}."
                        ),
                        "offline_seconds": down_for,
                        "offline_since": state.offline_since.isoformat() if state.offline_since else None,
                        "failed_checks": state.failures,
                        "last_error": state.last_error,
                        "version": probe.version,
                        "latency_ms": probe.latency_ms,
                        "models_loaded": [m.name for m in probe.loaded],
                        "server_process": process,
                    },
                )
            )
        elif state.online is None and not state.announced_offline:
            events.append(
                (
                    "ollama.online",
                    {
                        "description": f"The {task} runtime (Ollama {probe.version}) is reachable.",
                        "version": probe.version,
                        "latency_ms": probe.latency_ms,
                        "models_loaded": [m.name for m in probe.loaded],
                        "server_process": process,
                    },
                )
            )
        events += self._process_events(state, process, now)
        events += self._model_events(state, probe, now)
        events += self._idle_events(state, now)
        if state.online is not True:
            state.since = state.online_since = now
        state.online, state.failures, state.announced_offline = True, 0, False
        state.offline_since, state.last_online_at, state.last_error = None, now, None
        state.version = probe.version
        return events

    def _on_offline(self, state, probe: RuntimeProbe, now) -> list[tuple[str, dict[str, Any]]]:
        events: list[tuple[str, dict[str, Any]]] = []
        task = state.task.upper()
        state.failures += 1
        state.last_error = probe.error
        if state.online is not False and not state.announced_offline:
            state.offline_since = state.offline_since or now
            state.since = now
            up_for = (now - state.last_online_at).total_seconds() if state.last_online_at else None
            events.append(
                (
                    "ollama.connectivity_failed",
                    {
                        "description": (
                            f"The portal could not reach the {task} runtime. Error: {probe.error}. "
                            f"It was last seen online {human(up_for)} ago. The runtime is declared offline after "
                            f"{self._settings.runtime_offline_after} consecutive failed checks "
                            f"(one every {self._settings.runtime_monitor_interval_s:g}s)."
                        ),
                        "error": probe.error,
                        "last_online_at": state.last_online_at.isoformat() if state.last_online_at else None,
                        "endpoint_checks": ["/api/version", "/api/ps"],
                    },
                )
            )
        if state.online is not False:
            state.since = state.since if state.announced_offline else now
        state.online = False
        if state.failures >= self._settings.runtime_offline_after and not state.announced_offline:
            state.announced_offline = True
            events.append(self._offline_event(state, probe, now))
            state.loaded.clear()
            state.idle_announced = False
        return events

    def _offline_event(self, state, probe: RuntimeProbe, now) -> tuple[str, dict[str, Any]]:
        task = state.task.upper()
        lost = [
            {
                "name": name,
                "size_bytes": item.info.size_bytes,
                "loaded_for_seconds": (now - item.first_seen).total_seconds(),
                "idle_seconds": self.model_idle_seconds(state, name, now),
            }
            for name, item in state.loaded.items()
        ]
        idle = self.idle_seconds(state, now)
        up_for = (
            (state.last_online_at - state.online_since).total_seconds()
            if state.last_online_at and state.online_since
            else None
        )
        process_uptime = state.process["uptime_seconds"] if state.process else None
        cause = (
            "The server process was running earlier and is now unreachable, which indicates it was shut down, "
            "quit, crashed or the machine slept."
            if state.process
            else "The server was not reachable from the first check."
        )
        return (
            "ollama.offline",
            {
                "description": (
                    f"The {task} runtime is OFFLINE after {state.failures} consecutive failed checks. "
                    f"Error: {probe.error}. {cause} "
                    f"It had been monitored online for {human(up_for)} "
                    f"(server process uptime {human(process_uptime)}) "
                    f"and idle for {human(idle)} before the outage. "
                    f"{len(lost)} loaded model(s) were lost: {', '.join(m['name'] for m in lost) or 'none'}. "
                    "All requests to this service are rejected until it is restored; users see a notice."
                ),
                "error": probe.error,
                "offline_since": state.offline_since.isoformat() if state.offline_since else None,
                "failed_checks": state.failures,
                "monitored_online_seconds": up_for,
                "server_process_uptime_seconds": process_uptime,
                "idle_seconds_before_outage": idle,
                "models_lost": lost,
                "last_server_process": state.process,
                "last_online_at": state.last_online_at.isoformat() if state.last_online_at else None,
            },
        )

    def _process_events(self, state, process, now) -> list[tuple[str, dict[str, Any]]]:
        previous = state.process
        if not previous or not process or previous["started_at"] == process["started_at"]:
            return []
        return [
            (
                "ollama.restarted",
                {
                    "description": (
                        f"The Ollama server process was restarted between two checks (pid {previous['pid']} -> "
                        f"{process['pid']}). The previous process had been running for "
                        f"{human(previous['uptime_seconds'])}. All models were unloaded by the restart."
                    ),
                    "previous_process": previous,
                    "new_process": process,
                },
            )
        ]

    def _model_events(self, state, probe: RuntimeProbe, now) -> list[tuple[str, dict[str, Any]]]:
        events: list[tuple[str, dict[str, Any]]] = []
        current = {m.name: m for m in probe.loaded}
        arrived = [name for name in current if name not in state.loaded]
        for name in arrived:
            info = current[name]
            keep = "kept loaded indefinitely" if info.keep_forever else f"unloads at {info.expires_at}"
            events.append(
                (
                    "ollama.model_loaded",
                    {
                        "description": (
                            f"Model '{name}' was loaded into memory ({gib(info.size_bytes)}, "
                            f"{gib(info.vram_bytes)} on GPU, context {info.context_length}); {keep}."
                        ),
                        "model": name,
                        "size_bytes": info.size_bytes,
                        "vram_bytes": info.vram_bytes,
                        "context_length": info.context_length,
                        "expires_at": info.expires_at.isoformat() if info.expires_at else None,
                        "keep_forever": info.keep_forever,
                    },
                )
            )
        for name in [n for n in state.loaded if n not in current]:
            events.append(self._unloaded_event(state, name, bool(arrived), now))
        state.loaded = {
            name: LoadedState(info, state.loaded[name].first_seen if name in state.loaded else now)
            for name, info in current.items()
        }
        return events

    def _unloaded_event(self, state, name: str, replaced: bool, now) -> tuple[str, dict[str, Any]]:
        item = state.loaded[name]
        loaded_for = (now - item.first_seen).total_seconds()
        idle = self.model_idle_seconds(state, name, now)
        info = item.info
        slack = self._settings.runtime_monitor_interval_s * 2
        expired = (
            not info.keep_forever
            and info.expires_at is not None
            and (now - as_utc(info.expires_at)).total_seconds() > -slack
        )
        if expired:
            reason = "keep_alive_expired"
            text = f"it was idle for {human(idle)} and its keep-alive window elapsed, so Ollama released the memory"
        elif replaced:
            reason = "evicted_for_another_model"
            text = "another model was loaded at the same time and Ollama released this one to make room"
        else:
            reason = "stopped"
            text = (
                "it was stopped explicitly (`ollama stop`, an API request with keep_alive=0, or the portal Unload "
                "action) before its keep-alive expired"
            )
        return (
            "ollama.model_unloaded",
            {
                "description": (
                    f"Model '{name}' was unloaded after being in memory for {human(loaded_for)} "
                    f"({gib(info.size_bytes)} freed): {text}."
                ),
                "model": name,
                "reason": reason,
                "loaded_for_seconds": loaded_for,
                "idle_seconds": idle,
                "size_bytes": info.size_bytes,
                "scheduled_expiry": info.expires_at.isoformat() if info.expires_at else None,
            },
        )

    def _idle_events(self, state, now) -> list[tuple[str, dict[str, Any]]]:
        idle = self.idle_seconds(state, now)
        threshold = self._settings.runtime_idle_threshold_s
        if idle is None:
            state.idle_announced = False
            return []
        if idle >= threshold and not state.idle_announced:
            state.idle_announced = True
            return [
                (
                    "ollama.idle",
                    {
                        "description": (
                            f"The {state.task.upper()} runtime has had no requests for {human(idle)} while "
                            f"{len(state.loaded)} model(s) stayed loaded in memory: {', '.join(state.loaded)}."
                        ),
                        "idle_seconds": idle,
                        "models_loaded": list(state.loaded),
                        "last_request_at": state.last_request_at.isoformat() if state.last_request_at else None,
                    },
                )
            ]
        if idle < threshold and state.idle_announced:
            state.idle_announced = False
            return [
                (
                    "ollama.active",
                    {
                        "description": f"The {state.task.upper()} runtime received a request after being idle.",
                        "last_request_at": state.last_request_at.isoformat() if state.last_request_at else None,
                    },
                )
            ]
        return []

    def _memory_events(self, state, memory, now) -> list[tuple[str, dict[str, Any]]]:
        previous, state.memory_level = state.memory_level, memory.level
        if previous is None or previous == memory.level:
            return []
        loaded = {name: item.info.size_bytes for name, item in state.loaded.items()}
        return [
            (
                "ollama.memory_level_changed",
                {
                    "description": (
                        f"System memory moved from '{previous}' to '{memory.level}': {memory.percent}% used, "
                        f"{gib(memory.available)} available of {gib(memory.total)}, swap {memory.swap_percent}% used. "
                        f"Models currently loaded: {', '.join(f'{n} ({gib(s)})' for n, s in loaded.items()) or 'none'}."
                    ),
                    "from_level": previous,
                    "to_level": memory.level,
                    "models_loaded_bytes": loaded,
                },
            )
        ]

    @staticmethod
    def _memory_dict(memory, state: TaskState, process) -> dict[str, Any]:
        return {
            "total_bytes": memory.total,
            "available_bytes": memory.available,
            "used_percent": memory.percent,
            "swap_used_bytes": memory.swap_used,
            "swap_percent": memory.swap_percent,
            "level": memory.level,
            "ollama_models_bytes": sum(m.info.size_bytes for m in state.loaded.values()),
            "ollama_process_rss_bytes": process["rss_bytes"] if process else None,
        }

    def _append_history(self, state, probe: RuntimeProbe, memory, process, now) -> None:
        if state.history_at and (now - state.history_at).total_seconds() < HISTORY_STEP_S:
            return
        state.history_at = now
        state.history.append(
            {
                "ts": now.isoformat(),
                "online": 1 if probe.online else 0,
                "models": len(probe.loaded),
                "models_gib": round(sum(m.size_bytes for m in probe.loaded) / 2**30, 2),
                "memory": memory.percent,
                "swap": memory.swap_percent,
                "ollama_rss_gib": round(process["rss_bytes"] / 2**30, 2) if process else 0,
                "latency_ms": probe.latency_ms or 0,
            }
        )

    def status(self, task: str) -> dict[str, Any] | None:
        state = self._states.get(task)
        if state is None:
            return None
        now = utcnow()
        since = state.since
        return {
            "task": task,
            "state": "unknown" if state.online is None else ("online" if state.online else "offline"),
            "declared_offline": self.is_offline(task),
            "since": since,
            "state_seconds": (now - since).total_seconds() if since else None,
            "offline_since": state.offline_since,
            "offline_seconds": (now - state.offline_since).total_seconds() if state.offline_since else None,
            "failed_checks": state.failures,
            "last_error": state.last_error,
            "version": state.version,
            "latency_ms": state.latency_ms,
            "checked_at": state.checked_at,
            "check_interval_seconds": self._settings.runtime_monitor_interval_s,
            "last_request_at": state.last_request_at,
            "idle_seconds": self.idle_seconds(state, now),
            "idle_threshold_seconds": self._settings.runtime_idle_threshold_s,
            "server_process": state.process,
            "models": [
                {
                    "name": name,
                    "size_bytes": item.info.size_bytes,
                    "vram_bytes": item.info.vram_bytes,
                    "context_length": item.info.context_length,
                    "loaded_at": item.first_seen,
                    "loaded_seconds": (now - item.first_seen).total_seconds(),
                    "idle_seconds": self.model_idle_seconds(state, name, now),
                    "last_used_at": state.model_last_used.get(name),
                    "expires_at": None if item.info.keep_forever else item.info.expires_at,
                    "keep_forever": item.info.keep_forever,
                }
                for name, item in state.loaded.items()
            ],
        }

    def history(self, task: str) -> list[dict[str, Any]]:
        state = self._states.get(task)
        return list(state.history) if state else []


def _process_info() -> dict[str, Any] | None:
    server, runner_rss = None, 0
    for proc in psutil.process_iter(["pid", "name", "cmdline", "create_time", "memory_info"]):
        info = proc.info
        name = (info["name"] or "").lower()
        if not any(n in name for n in PROCESS_NAMES):
            continue
        rss = info["memory_info"].rss if info["memory_info"] else 0
        if name.startswith("llama-server") or "runner" in " ".join(info["cmdline"] or []):
            runner_rss += rss
        elif server is None or "serve" in (info["cmdline"] or []):
            server = (info, rss)
    if server is None:
        return None
    info, rss = server
    started = datetime.fromtimestamp(info["create_time"], tz=utcnow().tzinfo)
    return {
        "pid": info["pid"],
        "started_at": started.isoformat(),
        "uptime_seconds": (utcnow() - started).total_seconds(),
        "rss_bytes": rss + runner_rss,
        "server_rss_bytes": rss,
        "runner_rss_bytes": runner_rss,
    }
