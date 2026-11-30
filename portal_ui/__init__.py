from fastapi import FastAPI, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from portal_ui.deps import PortalRedirect
from portal_ui.rendering import BASE
from portal_ui.routes import admin, analytics, logs, pages, projects, system


def mount_portal(app: FastAPI) -> None:
    @app.exception_handler(PortalRedirect)
    async def redirect(request: Request, exc: PortalRedirect) -> Response:
        if request.headers.get("HX-Request"):
            return Response(status_code=200, headers={"HX-Redirect": exc.url})
        return RedirectResponse(exc.url, status_code=303)

    app.mount("/portal/static", StaticFiles(directory=BASE / "static"), name="portal-static")
    for module in (pages, projects, admin, analytics, system, logs):
        app.include_router(module.router)
