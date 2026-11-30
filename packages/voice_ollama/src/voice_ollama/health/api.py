from fastapi import APIRouter, Depends, Response

from voice_ollama.core.cli import OllamaCLI
from voice_ollama.core.client import OllamaClient
from voice_ollama.core.settings import OllamaSettings
from voice_ollama.health.checker import check_health
from voice_ollama.health.schemas import HealthReport


def build_router(settings: OllamaSettings, cli: OllamaCLI, client: OllamaClient, admin_dep) -> APIRouter:
    router = APIRouter(tags=["ollama"], dependencies=[Depends(admin_dep)])

    @router.get("/health", response_model=HealthReport)
    async def health(response: Response) -> HealthReport:
        report = await check_health(settings, cli, client)
        if not report.server_reachable:
            response.status_code = 503
        return report

    return router
