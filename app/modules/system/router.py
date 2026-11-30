from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.core.deps import Admin, Db
from app.modules.system import service
from app.modules.system.schemas import HistoryPoint, ModelInventory, ModelUsage, SystemSnapshot

router = APIRouter(prefix="/admin/system", tags=["admin: system"])

Days = Annotated[int, Query(ge=1, le=365)]


@router.get("/metrics", response_model=SystemSnapshot)
async def metrics(request: Request, _: Admin):
    return await request.app.state.host_metrics.snapshot()


@router.get("/history", response_model=list[HistoryPoint])
async def history(request: Request, _: Admin):
    return request.app.state.host_metrics.history()


@router.get("/models", response_model=ModelInventory)
async def models(request: Request, session: Db, _: Admin):
    return await service.model_inventory(session, request.app.state.runtimes)


@router.get("/model-usage", response_model=ModelUsage)
async def model_usage(session: Db, _: Admin, days: Days = 30):
    return await service.model_usage(session, days)


@router.get("/ollama")
async def ollama_status(request: Request, _: Admin):
    return request.app.state.monitor.status("llm") or {"state": "unknown"}


@router.get("/ollama/history")
async def ollama_history(request: Request, _: Admin):
    return request.app.state.monitor.history("llm")
