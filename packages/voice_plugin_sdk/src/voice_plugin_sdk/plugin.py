from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol

from fastapi import APIRouter

from voice_plugin_sdk.models import ModelSpec, Usage
from voice_plugin_sdk.runtime import ModelRuntime

ENTRY_POINT_GROUP = "voice_agent.plugins"


class ServiceContext(Protocol):
    async def authorize(self, model_name: str | None = None) -> ModelSpec: ...

    def track(self, model: ModelSpec | None = None) -> AbstractAsyncContextManager[Usage]: ...

    async def available_models(self) -> list[ModelSpec]: ...


@dataclass(frozen=True)
class PluginDeps:
    context: Callable[[str], Callable[..., Awaitable[ServiceContext]]]
    admin: Callable[..., Awaitable[object]]


@dataclass(frozen=True)
class PluginInstance:
    routers: Sequence[tuple[str, APIRouter]]
    service: str | None = None
    runtime: ModelRuntime | None = None
    on_shutdown: Callable[[], Awaitable[None]] | None = None


PluginFactory = Callable[[PluginDeps], PluginInstance]
