from pydantic import BaseModel


class PluginOut(BaseModel):
    name: str
    version: str | None
    service: str | None
    enabled: bool
    status: str
    error: str | None = None


class PluginPatch(BaseModel):
    enabled: bool
