import logging
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import (
    PROVIDER_BACKENDS,
    ApiError,
    BackendUnavailableError,
    ModelSpec,
    RemoteLookupError,
    resolve_reference,
    validate_model,
)

from app.core.deps import Principal
from app.db.models import AIModel, DownloadJob, ModelGrant, ModelStatus, ServiceGrant
from app.modules.audit import service as audit
from app.modules.models.schemas import ModelCreate, ModelInspect, ModelOut, ModelUpdate
from app.runtime.jobs import JobManager, latest_jobs_query
from app.runtime.registry import Runtimes, to_spec

log = logging.getLogger(__name__)


async def get_model(session: AsyncSession, model_id: int) -> AIModel:
    model = await session.get(AIModel, model_id)
    if model is None:
        raise ApiError(404, "model_not_found", "model not found")
    return model


async def register_model(
    session: AsyncSession, runtimes: Runtimes, actor_id: UUID, data: ModelCreate, ip: str | None
) -> AIModel:
    runtime = runtimes.for_task(data.task)
    model = AIModel(**data.model_dump(), status=ModelStatus.REGISTERED)
    session.add(model)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ApiError(409, "model_exists", "a model with this name already exists") from exc
    try:
        model.local_path = runtime.path_for(to_spec(model))
        if await runtime.installed(to_spec(model)):
            model.status = ModelStatus.DOWNLOADED
    except ValueError as exc:
        raise ApiError(422, "invalid_model", str(exc)) from exc
    except Exception as exc:
        log.exception("could not inspect model installation")
        raise ApiError(502, "runtime_error", "could not inspect the host for this model") from exc
    audit.record(
        session,
        actor_id,
        "model.registered",
        target_type="model",
        target_id=model.id,
        details={"name": model.name, "status": model.status},
        ip=ip,
    )
    await session.commit()
    return model


async def with_loaded_flags(session: AsyncSession, runtimes: Runtimes, models: Sequence[AIModel]) -> list[ModelOut]:
    loaded: set[int] = set()
    sizes: dict[int, int] = {}
    for task in {m.task for m in models} & runtimes.available_tasks():
        specs = [to_spec(m) for m in models if m.task == task and m.status == ModelStatus.DOWNLOADED]
        runtime = runtimes.for_task(task)
        try:
            loaded |= await runtime.loaded_ids(specs)
            sizes |= await runtime.local_sizes(specs)
        except Exception:
            log.warning("could not read loaded models or sizes for task %s", task, exc_info=True)
    return [
        ModelOut.model_validate(m).model_copy(update={"loaded": m.id in loaded, "size_bytes": sizes.get(m.id)})
        for m in models
    ]


async def inspect_reference(
    runtimes: Runtimes, task: str, provider: str, source_ref: str | None, repository_url: str | None
) -> ModelInspect:
    try:
        ref, url = resolve_reference(provider, source_ref, repository_url)
        validate_model(task, provider, next(iter(PROVIDER_BACKENDS[task][provider])), ref)
    except (ValueError, KeyError) as exc:
        raise ApiError(422, "invalid_model", str(exc)) from exc
    runtime = runtimes.for_task(task)
    try:
        size = await runtime.remote_size(provider, ref)
    except RemoteLookupError as exc:
        raise ApiError(502, "repository_unavailable", str(exc)) from exc
    spec = ModelSpec(id=0, name=ref, task=task, provider=provider, backend="", source_ref=ref)
    return ModelInspect(
        task=task,
        provider=provider,
        source_ref=ref,
        repository_url=url,
        size_bytes=size,
        installed=await runtime.installed(spec),
    )


async def list_models(session: AsyncSession, task: str | None, status: str | None) -> Sequence[AIModel]:
    stmt = select(AIModel).order_by(AIModel.task, AIModel.name)
    if task:
        stmt = stmt.where(AIModel.task == task)
    if status:
        stmt = stmt.where(AIModel.status == status)
    return (await session.scalars(stmt)).all()


async def update_model(
    session: AsyncSession, runtimes: Runtimes, actor_id: UUID, model_id: int, patch: ModelUpdate, ip: str | None
) -> AIModel:
    model = await get_model(session, model_id)
    changes = patch.model_dump(exclude_unset=True)
    if "config" in changes:
        await _unload_if_loaded(runtimes, model)
    for field, value in changes.items():
        setattr(model, field, value)
    audit.record(
        session,
        actor_id,
        "model.updated",
        target_type="model",
        target_id=model.id,
        details={"fields": list(changes)},
        ip=ip,
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        raise ApiError(409, "model_exists", "a model with this name already exists") from exc
    return model


async def delete_model(
    session: AsyncSession, runtimes: Runtimes, actor_id: UUID, model_id: int, purge: bool, ip: str | None
) -> None:
    model = await get_model(session, model_id)
    if model.status == ModelStatus.DOWNLOADING:
        raise ApiError(409, "model_busy", "model is downloading")
    if purge:
        await _run_runtime(runtimes.for_task(model.task).remove(to_spec(model)))
    else:
        await _unload_if_loaded(runtimes, model)
    audit.record(
        session,
        actor_id,
        "model.deleted",
        target_type="model",
        target_id=model.id,
        details={"name": model.name, "purged": purge},
        ip=ip,
    )
    await session.delete(model)
    await session.commit()


async def start_download(
    session: AsyncSession, jobs: JobManager, runtimes: Runtimes, actor_id: UUID, model_id: int, ip: str | None
) -> DownloadJob:
    model = await get_model(session, model_id)
    runtimes.for_task(model.task)
    if model.status == ModelStatus.DOWNLOADING:
        raise ApiError(409, "model_busy", "model is already downloading")
    audit.record(session, actor_id, "model.download_started", target_type="model", target_id=model.id, ip=ip)
    await session.commit()
    return await jobs.start(model_id)


async def load_model(session: AsyncSession, runtimes: Runtimes, actor_id: UUID, model_id: int, ip: str | None) -> None:
    model = await _require_downloaded(session, model_id)
    await _run_runtime(runtimes.for_task(model.task).load(to_spec(model)))
    audit.record(session, actor_id, "model.loaded", target_type="model", target_id=model.id, ip=ip)
    await session.commit()


async def unload_model(
    session: AsyncSession, runtimes: Runtimes, actor_id: UUID, model_id: int, ip: str | None
) -> None:
    model = await get_model(session, model_id)
    await _run_runtime(runtimes.for_task(model.task).unload(to_spec(model)))
    audit.record(session, actor_id, "model.unloaded", target_type="model", target_id=model.id, ip=ip)
    await session.commit()


async def set_default(session: AsyncSession, actor_id: UUID, model_id: int, ip: str | None) -> AIModel:
    model = await _require_downloaded(session, model_id)
    await session.execute(
        update(AIModel).where(AIModel.task == model.task, AIModel.id != model.id).values(is_default=False)
    )
    model.is_default = True
    audit.record(
        session,
        actor_id,
        "model.default_set",
        target_type="model",
        target_id=model.id,
        details={"task": model.task},
        ip=ip,
    )
    await session.commit()
    return model


async def list_jobs(session: AsyncSession, model_id: int | None) -> Sequence[DownloadJob]:
    return (await session.scalars(latest_jobs_query(model_id).limit(100))).all()


async def get_job(session: AsyncSession, job_id: UUID) -> DownloadJob:
    job = await session.get(DownloadJob, job_id)
    if job is None:
        raise ApiError(404, "job_not_found", "job not found")
    return job


async def available_models(session: AsyncSession, principal: Principal, task: str | None = None) -> Sequence[AIModel]:
    stmt = select(AIModel).where(AIModel.status == ModelStatus.DOWNLOADED).order_by(AIModel.task, AIModel.name)
    if task:
        stmt = stmt.where(AIModel.task == task)
    if principal.key_model_ids is not None:
        stmt = stmt.where(AIModel.id.in_(principal.key_model_ids))
    if principal.is_admin:
        return (await session.scalars(stmt)).all()
    granted_services = select(ServiceGrant.service).where(ServiceGrant.user_id == principal.user_id)
    all_models = select(ServiceGrant.service).where(ServiceGrant.user_id == principal.user_id, ServiceGrant.all_models)
    granted_models = select(ModelGrant.model_id).where(ModelGrant.user_id == principal.user_id)
    stmt = stmt.where(AIModel.task.in_(granted_services), AIModel.task.in_(all_models) | AIModel.id.in_(granted_models))
    if principal.key_services is not None:
        stmt = stmt.where(AIModel.task.in_(principal.key_services))
    return (await session.scalars(stmt)).all()


async def started_models(
    session: AsyncSession, runtimes: Runtimes, principal: Principal, task: str | None = None
) -> list[AIModel]:
    available = await available_models(session, principal, task)
    started: list[AIModel] = []
    for model_task in sorted({m.task for m in available} & runtimes.available_tasks()):
        group = [m for m in available if m.task == model_task]
        try:
            loaded = await runtimes.for_task(model_task).loaded_ids([to_spec(m) for m in group])
        except Exception:
            log.warning("could not read started models for task %s", model_task, exc_info=True)
            continue
        started.extend(m for m in group if m.id in loaded)
    return started


async def ensure_service_access(session: AsyncSession, principal: Principal, service: str) -> None:
    if principal.is_admin:
        return
    granted = await session.scalar(
        select(ServiceGrant.service).where(ServiceGrant.user_id == principal.user_id, ServiceGrant.service == service)
    )
    if granted is None:
        raise ApiError(
            403,
            "service_not_allowed",
            f"You do not have access to the {service.upper()} service. Ask an administrator to grant it.",
        )


async def _explain_unavailable(session: AsyncSession, principal: Principal, service: str, name: str) -> ApiError:
    model = await session.scalar(select(AIModel).where(AIModel.name == name, AIModel.task == service))
    if model is None:
        return ApiError(404, "model_not_available", f"The {service.upper()} model '{name}' does not exist.")
    if model.status != ModelStatus.DOWNLOADED:
        return ApiError(404, "model_unavailable", f"The model '{name}' is not available right now.")
    who = "This API key is" if principal.key_model_ids is not None else "You are"
    return ApiError(403, "model_not_allowed", f"{who} not allowed to use the model '{name}'. Choose another model.")


async def resolve_model(session: AsyncSession, principal: Principal, service: str, name: str | None) -> AIModel:
    candidates = await available_models(session, principal, service)
    if name is None:
        model = next((m for m in candidates if m.is_default), None)
        if model is None and principal.key_model_ids is not None and len(candidates) == 1:
            model = candidates[0]
        if model is None:
            raise ApiError(
                404,
                "no_default_model",
                f"No default {service.upper()} model is available to you. Specify a model in the request.",
            )
        return model
    model = next((m for m in candidates if m.name == name), None)
    if model is None:
        raise await _explain_unavailable(session, principal, service, name)
    return model


async def ensure_started(runtimes: Runtimes, model: AIModel) -> None:
    runtime = runtimes.for_task(model.task)
    try:
        started = model.id in await runtime.loaded_ids([to_spec(model)])
    except Exception as exc:
        log.warning("could not read started state for model %s", model.name, exc_info=True)
        raise ApiError(
            503, "model_state_unavailable", "The model service (Ollama) is not responding. Try again shortly."
        ) from exc
    if not started:
        raise ApiError(
            409, "model_not_started", f"The model '{model.name}' is not running. Ask an administrator to start it."
        )


async def _require_downloaded(session: AsyncSession, model_id: int) -> AIModel:
    model = await get_model(session, model_id)
    if model.status != ModelStatus.DOWNLOADED:
        raise ApiError(409, "model_not_downloaded", "model must be downloaded first")
    return model


async def _unload_if_loaded(runtimes: Runtimes, model: AIModel) -> None:
    if model.task not in runtimes.available_tasks() or model.status != ModelStatus.DOWNLOADED:
        return
    runtime, spec = runtimes.for_task(model.task), to_spec(model)
    if spec.id in await runtime.loaded_ids([spec]):
        await _run_runtime(runtime.unload(spec))


async def _run_runtime(awaitable) -> None:
    try:
        await awaitable
    except ApiError, BackendUnavailableError:
        raise
    except Exception as exc:
        log.exception("model runtime operation failed")
        raise ApiError(502, "runtime_error", (str(exc) or type(exc).__name__)[:300]) from exc
