from collections.abc import Mapping
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from voice_plugin_sdk import ApiError, PluginFactory, PluginSettings

from app.core.config import Settings, get_settings
from app.core.errors import register_error_handlers
from app.core.middleware import AccessLogMiddleware, BodyLimitMiddleware, HardeningMiddleware
from app.core.ratelimit import SlidingWindowLimiter
from app.db.session import Database
from app.logstore.setup import build_maintenance, start_logging
from app.modules.api_keys import router as api_keys
from app.modules.audit import router as audit
from app.modules.auth import router as auth
from app.modules.logs import router as logs
from app.modules.logs.service import LogService
from app.modules.models import router as models
from app.modules.models.catalog import load_catalog
from app.modules.plugins import router as plugins_admin
from app.modules.projects import router as projects
from app.modules.projects.activity import ProjectLocks
from app.modules.system import router as system
from app.modules.system.metrics import HostMetrics
from app.modules.usage import router as usage
from app.modules.users import router as users
from app.modules.users.service import ensure_admin
from app.plugins import load_plugins
from app.runtime.activity_refresh import ActivityRefreshTask
from app.runtime.jobs import JobManager
from app.runtime.log_maintenance import LogMaintenanceTask
from app.runtime.monitor import RuntimeMonitor
from app.runtime.registry import Runtimes
from app.runtime.sync import ModelSync
from portal_ui import mount_portal

API_PREFIX = "/api/v1"


def create_app(
    settings: Settings | None = None,
    plugin_factories: Mapping[str, tuple[PluginFactory, str]] | None = None,
    database: Database | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    db = database or Database(settings.database_url)
    pipeline = start_logging(settings)
    load_catalog(settings.model_catalog_file)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.log_maintenance.start()
        async with db.session() as session:
            await app.state.plugins.sync(session)
            if settings.admin_email and settings.admin_password:
                await ensure_admin(session, settings.admin_email, settings.admin_password.get_secret_value())
        await app.state.jobs.recover_interrupted()
        await app.state.model_sync.run(force=True)
        app.state.monitor.start()
        app.state.activity_refresh.start()
        yield
        await app.state.activity_refresh.stop()
        await app.state.monitor.stop()
        await app.state.jobs.shutdown()
        for plugin in app.state.plugins.loaded.values():
            if plugin.instance.on_shutdown:
                await plugin.instance.on_shutdown()
        await db.dispose()
        await app.state.log_maintenance.stop()
        await anyio.to_thread.run_sync(pipeline.flush)

    docs = {} if settings.enable_docs else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(title=settings.app_name, lifespan=lifespan, **docs)
    app.state.settings = settings
    app.state.db = db
    app.state.rate_limiter = SlidingWindowLimiter()
    app.state.login_limiter = SlidingWindowLimiter()
    app.state.auth_failure_limiter = SlidingWindowLimiter()
    app.state.github_import_limiter = SlidingWindowLimiter()
    app.state.activity_limiter = SlidingWindowLimiter()
    app.state.activity_locks = ProjectLocks()
    app.state.activity_refresh = ActivityRefreshTask(settings, db.sessionmaker, app.state.activity_locks)
    app.state.logs = LogService(settings)
    app.state.log_maintenance = LogMaintenanceTask(build_maintenance(settings))

    register_error_handlers(app)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
        )
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_mb * 1024 * 1024)
    app.add_middleware(AccessLogMiddleware, exclude=tuple(settings.log_access_exclude))
    app.add_middleware(HardeningMiddleware, hsts=settings.cookie_secure)

    api = APIRouter(prefix=API_PREFIX)
    for module in (
        auth.router,
        users.router,
        api_keys.me_router,
        api_keys.router,
        models.router,
        models.me_router,
        usage.router,
        usage.me_router,
        audit.router,
        logs.router,
        plugins_admin.router,
        system.router,
        projects.router,
        projects.admin_router,
    ):
        api.include_router(module)

    @api.get("/health", tags=["health"])
    async def health():
        try:
            async with db.session() as session:
                await session.execute(text("select 1"))
        except Exception as exc:
            raise ApiError(503, "database_unavailable", "database unavailable") from exc
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/portal/", status_code=307)

    app.include_router(api)
    mount_portal(app)
    app.state.plugins = load_plugins(app, plugin_factories)
    app.state.runtimes = Runtimes(app.state.plugins.runtimes())
    app.state.jobs = JobManager(db.sessionmaker, app.state.runtimes)
    app.state.model_sync = ModelSync(db.sessionmaker, app.state.runtimes)
    app.state.host_metrics = HostMetrics(settings, PluginSettings().models_dir)
    app.state.monitor = RuntimeMonitor(
        db.sessionmaker, app.state.runtimes, app.state.host_metrics, settings, app.state.logs
    )
    return app
