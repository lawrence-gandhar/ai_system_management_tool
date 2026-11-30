import uuid

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import ApiError

from app.db.models import PluginConfig
from app.modules.audit import service as audit
from app.modules.plugins.schemas import PluginOut
from app.plugins import PluginRegistry


def listing(registry: PluginRegistry) -> list[PluginOut]:
    loaded = [
        PluginOut(
            name=p.name,
            version=p.version,
            service=p.instance.service,
            enabled=registry.is_enabled(p.name),
            status="loaded",
        )
        for p in registry.loaded.values()
    ]
    failed = [
        PluginOut(name=n, version=None, service=None, enabled=False, status="failed", error=e)
        for n, e in registry.failed.items()
    ]
    return sorted(loaded + failed, key=lambda p: p.name)


async def set_enabled(
    session: AsyncSession, registry: PluginRegistry, actor_id: uuid.UUID, name: str, enabled: bool, ip: str | None
) -> None:
    if name not in registry.loaded:
        raise ApiError(404, "plugin_not_found", "plug-in not found")
    await session.execute(update(PluginConfig).where(PluginConfig.name == name).values(enabled=enabled))
    audit.record(
        session,
        actor_id,
        "plugin.enabled_set",
        target_type="plugin",
        target_id=name,
        details={"enabled": enabled},
        ip=ip,
    )
    await session.commit()
    registry.enabled[name] = enabled
