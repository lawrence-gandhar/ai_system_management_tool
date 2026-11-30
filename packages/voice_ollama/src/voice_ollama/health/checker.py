import shutil
import time

from voice_ollama.core.cli import OllamaCLI, OllamaCLIError
from voice_ollama.core.client import OllamaClient, OllamaError
from voice_ollama.core.settings import OllamaSettings
from voice_ollama.health.schemas import HealthReport


async def check_health(settings: OllamaSettings, cli: OllamaCLI, client: OllamaClient) -> HealthReport:
    report = HealthReport(
        cli_found=shutil.which(settings.bin) is not None,
        cli_version=None,
        server_reachable=False,
        server_version=None,
        latency_ms=None,
        installed=[],
        running=[],
    )
    if not report.cli_found:
        report.error = "ollama binary not found"
        return report
    started = time.perf_counter()
    try:
        report.server_version = await client.version()
    except OllamaError as exc:
        report.error = str(exc)
        report.cli_version = await _safe(cli.version())
        return report
    report.latency_ms = round((time.perf_counter() - started) * 1000, 1)
    report.server_reachable = True
    report.cli_version = await _safe(cli.version())
    try:
        report.installed, report.running = await cli.installed(), await cli.running()
    except OllamaCLIError as exc:
        report.error = str(exc)
    return report


async def _safe(awaitable):
    try:
        return await awaitable
    except OllamaCLIError, TimeoutError:
        return None
