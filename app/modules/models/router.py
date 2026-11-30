import uuid

from fastapi import APIRouter, Query, Request, Response

from app.core.deps import Admin, CurrentUser, Db, client_ip
from app.modules.models import service
from app.modules.models.catalog import catalog_by_task, load_catalog
from app.modules.models.schemas import (
    AvailableModel,
    JobOut,
    ModelCreate,
    ModelInspect,
    ModelOut,
    ModelUpdate,
    SyncOut,
    Task,
)

router = APIRouter(prefix="/admin", tags=["admin: models"])
me_router = APIRouter(prefix="/me", tags=["me"])


@router.get("/models", response_model=list[ModelOut])
async def list_models(request: Request, session: Db, _: Admin, task: Task | None = None, status: str | None = None):
    await request.app.state.model_sync.run(force=True)
    models = await service.list_models(session, task, status)
    return await service.with_loaded_flags(session, request.app.state.runtimes, models)


@router.get("/models/catalog")
async def catalog(request: Request, _: Admin):
    entries = load_catalog(request.app.state.settings.model_catalog_file)
    return catalog_by_task(entries, request.app.state.runtimes.available_tasks())


@router.get("/models/inspect", response_model=ModelInspect)
async def inspect(
    request: Request,
    _: Admin,
    task: Task,
    provider: str = Query(max_length=32),
    source_ref: str | None = Query(default=None, max_length=200),
    repository_url: str | None = Query(default=None, max_length=500),
):
    return await service.inspect_reference(request.app.state.runtimes, task, provider, source_ref, repository_url)


@router.post("/models/sync", response_model=SyncOut)
async def sync_models(request: Request, _: Admin):
    return await request.app.state.model_sync.run(force=True)


@router.post("/models", response_model=ModelOut, status_code=201)
async def register_model(body: ModelCreate, request: Request, session: Db, admin: Admin):
    model = await service.register_model(session, request.app.state.runtimes, admin.user_id, body, client_ip(request))
    return ModelOut.model_validate(model)


@router.get("/models/{model_id}", response_model=ModelOut)
async def get_model(model_id: int, request: Request, session: Db, _: Admin):
    model = await service.get_model(session, model_id)
    return (await service.with_loaded_flags(session, request.app.state.runtimes, [model]))[0]


@router.patch("/models/{model_id}", response_model=ModelOut)
async def update_model(model_id: int, body: ModelUpdate, request: Request, session: Db, admin: Admin):
    model = await service.update_model(
        session, request.app.state.runtimes, admin.user_id, model_id, body, client_ip(request)
    )
    return ModelOut.model_validate(model)


@router.delete("/models/{model_id}", status_code=204)
async def delete_model(model_id: int, request: Request, session: Db, admin: Admin, purge: bool = False):
    await service.delete_model(session, request.app.state.runtimes, admin.user_id, model_id, purge, client_ip(request))
    return Response(status_code=204)


@router.post("/models/{model_id}/download", response_model=JobOut, status_code=202)
async def download(model_id: int, request: Request, session: Db, admin: Admin):
    state = request.app.state
    return await service.start_download(
        session, state.jobs, state.runtimes, admin.user_id, model_id, client_ip(request)
    )


@router.post("/models/{model_id}/load", status_code=204)
async def load(model_id: int, request: Request, session: Db, admin: Admin):
    await service.load_model(session, request.app.state.runtimes, admin.user_id, model_id, client_ip(request))
    return Response(status_code=204)


@router.post("/models/{model_id}/unload", status_code=204)
async def unload(model_id: int, request: Request, session: Db, admin: Admin):
    await service.unload_model(session, request.app.state.runtimes, admin.user_id, model_id, client_ip(request))
    return Response(status_code=204)


@router.post("/models/{model_id}/default", response_model=ModelOut)
async def make_default(model_id: int, request: Request, session: Db, admin: Admin):
    return ModelOut.model_validate(await service.set_default(session, admin.user_id, model_id, client_ip(request)))


@router.get("/jobs", response_model=list[JobOut])
async def list_jobs(session: Db, _: Admin, model_id: int | None = None):
    return await service.list_jobs(session, model_id)


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: uuid.UUID, session: Db, _: Admin):
    return await service.get_job(session, job_id)


@me_router.get("/models", response_model=list[AvailableModel])
async def my_models(
    request: Request, session: Db, principal: CurrentUser, task: Task | None = None, started: bool = False
):
    await request.app.state.model_sync.run()
    if started:
        return await service.started_models(session, request.app.state.runtimes, principal, task)
    return await service.available_models(session, principal, task)
