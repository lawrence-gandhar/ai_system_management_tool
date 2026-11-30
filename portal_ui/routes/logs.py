import json
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field

from app.core.deps import Db
from app.core.types import utcnow
from app.logstore.query import MAX_QUERY_LENGTH, LogFilter
from app.logstore.reader import MAX_TOKEN_LENGTH, Page
from app.logstore.sections import Kind, Level, Section
from app.modules.logs.router import Logs
from app.modules.logs.service import build_filter
from app.modules.users import service as users
from portal_ui.deps import PortalAdmin
from portal_ui.rendering import PortalRoute, render

router = APIRouter(prefix="/portal", route_class=PortalRoute, include_in_schema=False)

PAGE_SIZE = 50
TAIL_SIZE = 100
RANGES = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7), "30d": timedelta(days=30)}
PRESETS: dict[str, dict] = {
    "": {},
    "ollama": {"sections": [Section.OLLAMA], "kinds": [Kind.AUDIT]},
}
OLLAMA_ACTIONS = tuple(
    f"ollama.{name}"
    for name in (
        "connectivity_failed",
        "offline",
        "online",
        "restarted",
        "model_loaded",
        "model_unloaded",
        "idle",
        "active",
        "memory_level_changed",
        "monitor_started",
    )
)

Token = Annotated[str, Query(min_length=1, max_length=MAX_TOKEN_LENGTH)]


class LogForm(BaseModel):
    preset: Literal["", "ollama"] = ""
    section: Section | Literal[""] = ""
    kind: Kind | Literal[""] = ""
    level: Level | Literal[""] = ""
    actor_id: str = Field("", max_length=64)
    action: str = Field("", max_length=200)
    request_id: str = Field("", max_length=64)
    q: str = Field("", max_length=MAX_QUERY_LENGTH)
    range: Literal["1h", "24h", "7d", "30d", "all"] = "24h"
    live: bool = False

    def to_filter(self) -> LogFilter:
        criteria = {
            "sections": [self.section] if self.section else [],
            "kinds": [self.kind] if self.kind else [],
            **PRESETS[self.preset],
        }
        return build_filter(
            **criteria,
            levels=[self.level] if self.level else [],
            query=self.q,
            start=utcnow() - RANGES[self.range] if self.range in RANGES else None,
            actor_id=self.actor_id,
            action=self.action,
            request_id=self.request_id,
        )


Form = Annotated[LogForm, Query()]


async def _rows(request: Request, session: Db, template: str, page: Page, form: LogForm) -> Response:
    actors = await users.emails_by_id(session, (row["actor_id"] for row in page.items if row.get("actor_id")))
    return render(request, template, page=page, form=form, actors=actors)


async def log_view(request: Request, session: Db, principal: PortalAdmin, form: LogForm) -> dict:
    members, _ = await users.list_users(session, query=None, role=None, status=None, page=1, size=200)
    return {
        "principal": principal,
        "form": form,
        "members": members,
        "sections": list(Section),
        "kinds": list(Kind),
        "levels": list(Level),
        "ollama_actions": OLLAMA_ACTIONS,
        "health": request.app.state.logs.overview()["health"],
    }


@router.get("/logs")
async def logs_page(request: Request, session: Db, principal: PortalAdmin, form: Form) -> Response:
    return render(request, "logs.html", **await log_view(request, session, principal, form))


@router.get("/logs/results")
async def results(request: Request, session: Db, logs: Logs, _: PortalAdmin, form: Form, cursor: Token | None = None):
    page = await logs.search(form.to_filter(), cursor=cursor, limit=PAGE_SIZE)
    template = "partials/log_more.html" if cursor else "partials/log_results.html"
    return await _rows(request, session, template, page, form)


@router.get("/logs/tail")
async def tail(request: Request, session: Db, logs: Logs, _: PortalAdmin, form: Form, after: Token):
    page = await logs.tail(form.to_filter(), after=after, limit=TAIL_SIZE)
    return await _rows(request, session, "partials/log_tail.html", page, form)


@router.get("/logs/entry/{entry_id}")
async def entry(request: Request, logs: Logs, _: PortalAdmin, entry_id: str):
    found = await logs.entry(entry_id)
    return render(
        request,
        "partials/log_entry.html",
        entry=found,
        body=json.dumps(found, indent=2, ensure_ascii=False),
    )
