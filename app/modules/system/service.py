import logging
from collections import Counter, defaultdict
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import repository_url_for

from app.core.types import utcnow
from app.db.models import AIModel, ModelGrant, ModelStatus, ServiceGrant, User
from app.modules.system.schemas import (
    ModelInventory,
    ModelRow,
    ModelUsage,
    ModelUsageRow,
    TaskCounts,
    UnregisteredModel,
)
from app.modules.usage import analytics
from app.modules.usage.analytics import Filters
from app.runtime.registry import Runtimes, to_spec

log = logging.getLogger(__name__)


async def model_inventory(session: AsyncSession, runtimes: Runtimes) -> ModelInventory:
    models = (await session.scalars(select(AIModel).order_by(AIModel.task, AIModel.name))).all()
    host: dict[tuple[str, str], dict[str, object]] = {}
    unreachable: list[str] = []
    for task in sorted(runtimes.available_tasks()):
        runtime = runtimes.for_task(task)
        if runtime.discovery_provider is None:
            continue
        try:
            found = await runtime.discover()
        except Exception:
            log.warning("model discovery failed for task %s", task, exc_info=True)
            unreachable.append(task)
            continue
        host[(task, runtime.discovery_provider)] = {runtime.canonical_ref(m.source_ref): m for m in found}

    loaded: set[int] = set()
    sizes: dict[int, int] = {}
    rows: list[ModelRow] = []
    registered_refs: dict[tuple[str, str], set[str]] = defaultdict(set)
    for model in models:
        runtime = runtimes.for_task(model.task) if model.task in runtimes.available_tasks() else None
        ref = runtime.canonical_ref(model.source_ref) if runtime else model.source_ref
        registered_refs[(model.task, model.provider)].add(ref)
        discovered = host.get((model.task, model.provider))
        if discovered is not None:
            item = discovered.get(ref)
            on_host = item is not None
        elif runtime is not None and model.status == ModelStatus.DOWNLOADED:
            on_host = await runtime.installed(to_spec(model))
        else:
            on_host = False
        rows.append(
            ModelRow(
                id=model.id,
                name=model.name,
                task=model.task,
                provider=model.provider,
                repository_url=model.repository_url,
                status=model.status,
                size_bytes=0,
                on_host=on_host,
                loaded=False,
                is_default=model.is_default,
            )
        )
    for task in {m.task for m in models} & runtimes.available_tasks():
        specs = [to_spec(m) for m in models if m.task == task and m.status == ModelStatus.DOWNLOADED]
        try:
            runtime = runtimes.for_task(task)
            loaded |= await runtime.loaded_ids(specs)
            sizes |= await runtime.local_sizes(specs)
        except Exception:
            log.warning("could not read loaded models or sizes for task %s", task, exc_info=True)
    rows = [r.model_copy(update={"loaded": r.id in loaded, "size_bytes": sizes.get(r.id, 0)}) for r in rows]

    unregistered = [
        UnregisteredModel(
            name=item.name,
            task=task,
            provider=provider,
            repository_url=repository_url_for(provider, item.source_ref),
            size_bytes=item.size_bytes,
        )
        for (task, provider), found in host.items()
        for ref, item in found.items()
        if ref not in registered_refs[(task, provider)]
    ]
    tasks = sorted({m.task for m in models} | {u.task for u in unregistered})
    status_count = Counter(m.status for m in models)
    return ModelInventory(
        registered=len(models),
        downloaded=status_count[ModelStatus.DOWNLOADED],
        downloading=status_count[ModelStatus.DOWNLOADING],
        failed=status_count[ModelStatus.FAILED],
        unregistered=len(unregistered),
        missing_on_host=sum(1 for r in rows if r.status == ModelStatus.DOWNLOADED and not r.on_host),
        loaded=len(loaded),
        total_size_bytes=sum(r.size_bytes for r in rows) + sum(u.size_bytes for u in unregistered),
        by_task=[
            TaskCounts(
                task=task,
                registered=sum(1 for m in models if m.task == task),
                downloaded=sum(1 for m in models if m.task == task and m.status == ModelStatus.DOWNLOADED),
                unregistered=sum(1 for u in unregistered if u.task == task),
            )
            for task in tasks
        ],
        models=rows,
        unregistered_models=unregistered,
        unreachable_tasks=unreachable,
    )


async def _granted_users(session: AsyncSession, models: list[AIModel]) -> dict[int, int]:
    live = select(User.id).where(User.deleted_at.is_(None))
    all_models = (
        await session.execute(
            select(ServiceGrant.service, ServiceGrant.user_id).where(
                ServiceGrant.all_models.is_(True), ServiceGrant.user_id.in_(live)
            )
        )
    ).all()
    explicit = (
        await session.execute(select(ModelGrant.model_id, ModelGrant.user_id).where(ModelGrant.user_id.in_(live)))
    ).all()
    by_task: dict[str, set] = defaultdict(set)
    for service, user_id in all_models:
        by_task[service].add(user_id)
    by_model: dict[int, set] = defaultdict(set)
    for model_id, user_id in explicit:
        by_model[model_id].add(user_id)
    return {m.id: len(by_task[m.task] | by_model[m.id]) for m in models}


async def model_usage(session: AsyncSession, days: int) -> ModelUsage:
    filters = Filters(start=utcnow() - timedelta(days=days))
    adoption = await analytics.model_adoption(session, filters)
    models = list((await session.scalars(select(AIModel))).all())
    by_name = {m.name: m for m in models}
    granted = await _granted_users(session, models)
    total_users = await session.scalar(select(func.count(User.id)).where(User.deleted_at.is_(None))) or 0
    seen = {a.model_name for a in adoption}
    rows = [
        ModelUsageRow(
            model_name=a.model_name,
            service=a.service,
            status=by_name[a.model_name].status if a.model_name in by_name else None,
            users=a.users,
            granted_users=granted.get(by_name[a.model_name].id, 0) if a.model_name in by_name else 0,
            requests=a.requests,
            tokens=a.tokens,
            error_rate=round(a.errors / a.requests * 100, 1) if a.requests else 0.0,
        )
        for a in adoption
    ] + [
        ModelUsageRow(
            model_name=m.name,
            service=m.task,
            status=m.status,
            users=0,
            granted_users=granted.get(m.id, 0),
            requests=0,
            tokens=0,
            error_rate=0.0,
        )
        for m in models
        if m.name not in seen
    ]
    return ModelUsage(
        days=days, active_users=await analytics.active_users(session, filters), total_users=total_users, rows=rows
    )
