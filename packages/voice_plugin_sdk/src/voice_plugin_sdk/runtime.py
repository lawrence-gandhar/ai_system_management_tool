from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import anyio.to_thread

from voice_plugin_sdk.downloads import ProgressCallback, dir_size, hf_remote_size, hf_snapshot_download, safe_remove
from voice_plugin_sdk.errors import RemoteLookupError
from voice_plugin_sdk.models import ModelSpec
from voice_plugin_sdk.settings import PluginSettings


class BackendUnavailableError(RuntimeError):
    pass


@contextmanager
def _missing_dependency_guard(spec: ModelSpec):
    try:
        yield
    except ImportError as exc:
        raise BackendUnavailableError(f"backend '{spec.backend}' is missing dependency '{exc.name}'") from exc


class Backend(Protocol):
    def load(self, spec: ModelSpec) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class DiscoveredModel:
    name: str
    source_ref: str
    backend: str
    size_bytes: int = 0


@dataclass(frozen=True)
class LoadedModelInfo:
    name: str
    size_bytes: int = 0
    vram_bytes: int = 0
    context_length: int | None = None
    expires_at: datetime | None = None
    keep_forever: bool = False


@dataclass(frozen=True)
class RuntimeProbe:
    online: bool
    latency_ms: float | None = None
    version: str | None = None
    error: str | None = None
    loaded: tuple[LoadedModelInfo, ...] = ()


class ModelRuntime(ABC):
    discovery_provider: str | None = None

    async def probe(self) -> RuntimeProbe | None:
        return None

    async def discover(self) -> list[DiscoveredModel]:
        return []

    def canonical_ref(self, ref: str) -> str:
        return ref

    async def remote_size(self, provider: str, ref: str) -> int | None:
        return None

    async def local_sizes(self, specs: Sequence[ModelSpec]) -> dict[int, int]:
        return {}

    @abstractmethod
    def path_for(self, spec: ModelSpec) -> str | None: ...

    @abstractmethod
    async def installed(self, spec: ModelSpec) -> bool: ...

    @abstractmethod
    async def download(self, spec: ModelSpec, on_progress: ProgressCallback) -> None: ...

    @abstractmethod
    async def remove(self, spec: ModelSpec) -> None: ...

    @abstractmethod
    async def load(self, spec: ModelSpec) -> None: ...

    @abstractmethod
    async def unload(self, spec: ModelSpec) -> None: ...

    @abstractmethod
    async def loaded_ids(self, specs: Sequence[ModelSpec]) -> set[int]: ...


class LocalRuntime(ModelRuntime):
    task: str

    def __init__(self, settings: PluginSettings, backends: Mapping[str, Callable[[], Any]]):
        self.settings = settings
        self._backends = backends
        self._loaded: dict[int, Any] = {}
        # MLX binds arrays to the creating thread, so every backend call shares this one.
        self._model_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"{type(self).__name__}-model")

    def path_for(self, spec: ModelSpec) -> str | None:
        return str(self.settings.models_dir / spec.task / spec.source_ref)

    async def installed(self, spec: ModelSpec) -> bool:
        path = self.path_for(spec)
        return path is not None and Path(path).exists()

    async def remote_size(self, provider: str, ref: str) -> int | None:
        if provider != "huggingface":
            return None
        try:
            return await anyio.to_thread.run_sync(hf_remote_size, ref)
        except Exception as exc:
            raise RemoteLookupError(f"could not read '{ref}' from Hugging Face") from exc

    async def local_sizes(self, specs: Sequence[ModelSpec]) -> dict[int, int]:
        paths = {s.id: Path(p) for s in specs if (p := self.path_for(s)) and Path(p).exists()}
        sizes = await anyio.to_thread.run_sync(lambda: {i: dir_size(p) for i, p in paths.items()})
        return sizes

    async def download(self, spec: ModelSpec, on_progress: ProgressCallback) -> None:
        if spec.provider != "huggingface":
            raise ValueError(f"download not supported for provider '{spec.provider}'")
        await anyio.to_thread.run_sync(hf_snapshot_download, spec.source_ref, Path(self.path_for(spec)), on_progress)

    async def remove(self, spec: ModelSpec) -> None:
        await self.unload(spec)
        path = self.path_for(spec)
        if path:
            await anyio.to_thread.run_sync(safe_remove, Path(path), self.settings.models_dir)

    async def load(self, spec: ModelSpec) -> None:
        await self._on_model_thread(self._backend_for, spec)

    async def unload(self, spec: ModelSpec) -> None:
        await self._on_model_thread(self._discard, spec.id)

    async def loaded_ids(self, specs: Sequence[ModelSpec]) -> set[int]:
        return {s.id for s in specs if s.id in self._loaded}

    async def run(self, spec: ModelSpec, call: Callable[[Any], Any]) -> Any:
        def invoke():
            backend = self._backend_for(spec)
            with _missing_dependency_guard(spec):
                return call(backend)

        return await self._on_model_thread(invoke)

    async def _on_model_thread(self, func: Callable[..., Any], *args: Any) -> Any:
        return await anyio.to_thread.run_sync(lambda: self._model_thread.submit(func, *args).result())

    def _backend_for(self, spec: ModelSpec) -> Any:
        backend = self._loaded.get(spec.id)
        if backend is None:
            factory = self._backends.get(spec.backend)
            if factory is None:
                raise BackendUnavailableError(f"backend '{spec.backend}' is not available")
            backend = factory()
            with _missing_dependency_guard(spec):
                backend.load(spec)
            self._loaded[spec.id] = backend
        return backend

    def _discard(self, model_id: int) -> None:
        backend = self._loaded.pop(model_id, None)
        if backend is not None:
            backend.close()
