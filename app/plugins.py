import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib.metadata import entry_points

from fastapi import Depends, FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import (
    ENTRY_POINT_GROUP,
    ApiError,
    ModelRuntime,
    PluginDeps,
    PluginFactory,
    PluginInstance,
)

from app.core.deps import require_admin, service_principal
from app.db.models import PluginConfig
from app.modules.usage.context import HostServiceContext

log = logging.getLogger(__name__)


@dataclass
class LoadedPlugin:
    name: str
    version: str
    instance: PluginInstance


@dataclass
class PluginRegistry:
    loaded: dict[str, LoadedPlugin] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    enabled: dict[str, bool] = field(default_factory=dict)

    def is_enabled(self, name: str) -> bool:
        return self.enabled.get(name, True)

    def runtimes(self) -> dict[str, ModelRuntime]:
        return {
            p.instance.service: p.instance.runtime
            for p in self.loaded.values()
            if p.instance.service and p.instance.runtime
        }

    async def sync(self, session: AsyncSession) -> None:
        rows = {row.name: row for row in await session.scalars(select(PluginConfig))}
        for name in self.loaded:
            if name not in rows:
                session.add(PluginConfig(name=name, enabled=True))
        await session.commit()
        self.enabled = {name: rows[name].enabled if name in rows else True for name in self.loaded}


def _context_dependency(service: str) -> Callable:
    async def dependency(request: Request, principal=Depends(service_principal)) -> HostServiceContext:
        return HostServiceContext(request, principal, service)

    return dependency


def _enabled_guard(name: str) -> Callable:
    async def guard(request: Request) -> None:
        if not request.app.state.plugins.is_enabled(name):
            raise ApiError(404, "service_disabled", f"service '{name}' is disabled")

    return guard


def discover_factories() -> dict[str, tuple[PluginFactory, str]]:
    return {
        ep.name: (ep.load(), ep.dist.version if ep.dist else "unknown") for ep in entry_points(group=ENTRY_POINT_GROUP)
    }


def load_plugins(app: FastAPI, factories: Mapping[str, tuple[PluginFactory, str]] | None = None) -> PluginRegistry:
    registry = PluginRegistry()
    deps = PluginDeps(context=_context_dependency, admin=require_admin)
    for name, (factory, version) in (factories if factories is not None else discover_factories()).items():
        try:
            instance = factory(deps)
        except Exception as exc:
            log.exception("plug-in '%s' failed to load", name)
            registry.failed[name] = f"{type(exc).__name__}: {exc}"[:300]
            continue
        for prefix, router in instance.routers:
            app.include_router(router, prefix=prefix, dependencies=[Depends(_enabled_guard(name))])
        registry.loaded[name] = LoadedPlugin(name, version, instance)
    return registry
