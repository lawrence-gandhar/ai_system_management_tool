import json
import logging
from pathlib import Path

from pydantic import BaseModel

from app.modules.models.schemas import ModelCreate

log = logging.getLogger(__name__)


class Catalog(BaseModel):
    models: list[ModelCreate]


def load_catalog(path: Path) -> list[ModelCreate]:
    if not path.is_file():
        log.warning("model catalog %s not found; no suggested models will be offered", path)
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return Catalog.model_validate(raw).models


def catalog_by_task(entries: list[ModelCreate], tasks: set[str] | None = None) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {t: [] for t in sorted(tasks or {e.task for e in entries})}
    for entry in entries:
        if entry.task in grouped:
            grouped[entry.task].append(
                entry.model_dump(include={"name", "provider", "backend", "source_ref", "repository_url"})
            )
    return grouped
