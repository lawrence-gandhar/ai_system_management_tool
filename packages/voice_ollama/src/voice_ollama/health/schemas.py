from pydantic import BaseModel


class HealthReport(BaseModel):
    cli_found: bool
    cli_version: str | None
    server_reachable: bool
    server_version: str | None
    latency_ms: float | None
    installed: list[dict[str, str]]
    running: list[dict[str, str]]
    error: str | None = None
