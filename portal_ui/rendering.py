from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from app.runtime.monitor import human

BASE = Path(__file__).parent


def runtime_alerts(request: Request) -> dict[str, Any]:
    monitor = getattr(request.app.state, "monitor", None)
    offline = [s for s in monitor.states() if monitor.is_offline(s.task)] if monitor else []
    return {"runtime_alerts": offline}


def compact(value: int | float | None) -> str:
    number = int(value or 0)
    sign, scaled = ("-" if number < 0 else ""), float(abs(number))
    if scaled < 1000:
        return f"{sign}{int(scaled)}"
    for suffix in ("K", "M", "B"):
        scaled /= 1000
        if round(scaled, 1) < 1000 or suffix == "B":
            return f"{sign}{scaled:.1f}".removesuffix(".0") + suffix
    return f"{sign}{scaled:.1f}"


templates = Jinja2Templates(directory=BASE / "templates", context_processors=[runtime_alerts])
templates.env.filters["duration"] = human
templates.env.filters["compact"] = compact
templates.env.globals["nav"] = (
    ("Dashboard", "/portal/", False, "layout"),
    ("Projects", "/portal/projects", False, "folder"),
    ("API keys", "/portal/keys", False, "key"),
    ("Playground", "/portal/playground", False, "flask"),
    ("System", "/portal/system", True, "cpu"),
    ("Ollama", "/portal/ollama", True, "activity"),
    ("Models", "/portal/models", True, "box"),
    ("Users", "/portal/users", True, "users"),
    ("Analytics", "/portal/analytics", True, "chart"),
    ("Staff activity", "/portal/activity", True, "chart"),
    ("Logs", "/portal/logs", True, "list"),
    ("Plugins", "/portal/plugins", True, "plug"),
)


def render(request: Request, name: str, **context: Any) -> Response:
    return templates.TemplateResponse(request, name, {"app_name": request.app.state.settings.app_name, **context})


def flash(request: Request, message: str, kind: str = "error") -> Response:
    response = render(request, "partials/flash.html", message=message, kind=kind)
    response.headers["HX-Retarget"] = "#flash"
    response.headers["HX-Reswap"] = "innerHTML"
    return response


def describe_validation(errors: list[dict]) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'] if p != 'body')}: {e['msg']}" for e in errors)


class PortalRoute(APIRoute):
    def get_route_handler(self) -> Callable:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await original(request)
            except HTTPException as exc:
                if "application/json" in request.headers.get("Accept", ""):
                    return JSONResponse({"error": {"message": str(exc.detail)}}, status_code=exc.status_code)
                if request.headers.get("HX-Request"):
                    return flash(request, str(exc.detail))
                response = render(request, "error.html", message=str(exc.detail), status=exc.status_code)
                response.status_code = exc.status_code
                return response
            except RequestValidationError as exc:
                return flash(request, describe_validation(exc.errors()))
            except ValidationError as exc:
                return flash(request, describe_validation(exc.errors()))

        return handler
