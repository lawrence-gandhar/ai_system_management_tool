from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    task: str
    provider: str
    backend: str
    source_ref: str
    local_path: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    created: int = 0


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    characters: int = 0
    audio_seconds: float = 0.0
    input_text: str | None = None
    output: list[str] = field(default_factory=list)
