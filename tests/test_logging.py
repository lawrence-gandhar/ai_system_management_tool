import logging
import subprocess
import sys

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import PROJECT_ROOT, Settings
from app.db.models import User
from app.logstore.pipeline import configure_logging, get_pipeline, shutdown_logging
from app.logstore.query import LogFilter
from app.logstore.reader import full
from app.logstore.schema import build_record
from app.logstore.sections import Kind, Level, Section, section_for_module
from app.logstore.writer import StreamWriter, WriteFailed
from app.modules.audit import service as audit
from tests.conftest import make_user


async def entries(app, **criteria):
    get_pipeline().flush()
    page = await app.state.logs.search(LogFilter.build(**criteria), limit=200, project=full)
    return page.items


async def test_audit_is_written_only_after_commit(app):
    async with app.state.db.session() as session:
        audit.record(session, None, "user.rolled_back")
        await session.rollback()
        audit.record(session, None, "user.abandoned")
    async with app.state.db.session() as session:
        audit.record(session, None, "user.committed")
        assert await entries(app, kinds=[Kind.AUDIT]) == []
        await session.commit()
    assert [e["action"] for e in await entries(app, kinds=[Kind.AUDIT])] == ["user.committed"]


async def test_failed_commit_writes_no_audit_entry(app):
    await make_user(app, "taken@example.com")
    before = await entries(app, kinds=[Kind.AUDIT])
    async with app.state.db.session() as session:
        session.add(User(email="taken@example.com", full_name="x", role="staff", hashed_password="x"))
        audit.record(session, None, "user.never")
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()
        await session.commit()
    assert await entries(app, kinds=[Kind.AUDIT]) == before


async def test_unwritable_audit_storage_blocks_the_transaction(app, monkeypatch):
    def refuse(self):
        raise PermissionError("read-only")

    monkeypatch.setattr(StreamWriter, "ensure_writable", refuse)
    async with app.state.db.session() as session:
        session.add(User(email="blocked@example.com", full_name="x", role="staff", hashed_password="x"))
        audit.record(session, None, "user.created")
        with pytest.raises(PermissionError):
            await session.commit()
    async with app.state.db.session() as session:
        assert await session.scalar(select(User).where(User.email == "blocked@example.com")) is None


async def test_write_failure_after_commit_is_reported_and_retried(app, monkeypatch, capfd):
    def fail(self, records):
        raise WriteFailed(0, OSError("disk full"))

    monkeypatch.setattr(StreamWriter, "append", fail)
    async with app.state.db.session() as session:
        audit.record(session, None, "user.pending")
        await session.commit()
    health = get_pipeline().health()
    assert not health.healthy and health.pending == 1
    assert "user.pending" in capfd.readouterr().err
    monkeypatch.undo()
    get_pipeline().write_now(())
    assert get_pipeline().health().healthy
    assert [e["action"] for e in await entries(app, kinds=[Kind.AUDIT])] == ["user.pending"]


async def test_request_id_links_audit_and_access_entries(app, client, admin):
    response = await client.post("/api/v1/auth/login", json={"email": "admin@example.com", "password": "wrong-pass"})
    request_id = response.headers["X-Request-ID"]
    linked = await entries(app, request_id=request_id)
    assert {(e["section"], e["kind"]) for e in linked} == {("auth", "audit"), ("auth", "access")}
    access = next(e for e in linked if e["kind"] == "access")
    assert (access["status"], access["method"], access["level"]) == (401, "POST", "warning")
    assert access["source"] == "api" and "wrong-pass" not in str(linked)


async def test_access_entries_cover_plugins_portal_errors_and_exclusions(app, client, admin):
    await client.get("/api/v1/admin/logs", headers=admin)
    await client.get("/v1/models", headers=admin)
    await client.get("/portal/static/css/portal.css")
    await client.get("/portal/static/missing.css")
    await client.get("/nowhere?token=abc123")
    await client.post("/api/v1/auth/login", content=b"x" * (6 * 1024 * 1024))
    seen = {(e["path"], e["status"]): e for e in await entries(app, kinds=[Kind.ACCESS])}
    assert seen["/api/v1/admin/logs", 200]["section"] == "logs" and seen["/api/v1/admin/logs", 200]["actor_id"]
    assert seen["/v1/models", 200]["section"] == "llm"
    assert ("/portal/static/css/portal.css", 200) not in seen
    assert seen["/portal/static/missing.css", 404]["section"] == "portal"
    assert seen["/nowhere", 404]["query"] == "token=[redacted]"
    assert ("/api/v1/auth/login", 413) in seen


async def test_unhandled_errors_land_in_the_owning_section(app, client, admin, monkeypatch):
    async def boom(*_, **__):
        raise RuntimeError("kaboom")

    monkeypatch.setattr("app.modules.users.service.list_users", boom)
    with pytest.raises(RuntimeError):
        await client.get("/api/v1/admin/users", headers=admin)
    found = await entries(app, sections=[Section.USERS], levels=[Level.ERROR])
    assert {e["kind"] for e in found} == {"app", "access"}
    assert len({e["request_id"] for e in found}) == 1
    assert "kaboom" in next(e for e in found if e["kind"] == "app")["exception"]


async def test_stdlib_loggers_route_to_their_sections(app):
    logging.getLogger("app.modules.models.service").warning("model %s", "trouble", extra={"model": "q"})
    logging.getLogger("voice_tts.api").info("speaking")
    logging.getLogger("httpx").info("noise")
    found = {e["message"]: e for e in await entries(app, kinds=[Kind.APP])}
    assert found["model trouble"]["section"] == "models" and found["model trouble"]["details"] == {"model": "q"}
    assert found["speaking"]["section"] == "tts" and "noise" not in found
    assert (app.state.settings.log_dir / "models" / "app").is_dir()


def test_every_router_maps_to_a_section(settings):
    from app.db.session import Database
    from app.main import create_app

    application = create_app(settings, database=Database("sqlite+aiosqlite://"))
    modules = {r.endpoint.__module__ for r in application.routes if hasattr(r, "endpoint")}
    framework = ("fastapi.", "starlette.", "app.main")
    assert [m for m in modules if section_for_module(m) is Section.CORE and not m.startswith(framework)] == []


def test_queue_overflow_is_counted(tmp_path, monkeypatch):
    import threading

    release = threading.Event()
    original = StreamWriter.append

    def slow(self, records):
        release.wait(5)
        original(self, records)

    monkeypatch.setattr(StreamWriter, "append", slow)
    pipeline = configure_logging(tmp_path, level="INFO", max_bytes=10_000, queue_size=1)
    for i in range(50):
        pipeline.submit(build_record(Section.CORE, Kind.APP, Level.INFO, str(i)))
    assert pipeline.health().dropped > 0
    release.set()
    shutdown_logging()


def test_log_dir_is_anchored_to_the_project(settings):
    values = settings.model_dump(exclude={"log_dir"})
    assert Settings(**values, log_dir="custom").log_dir == PROJECT_ROOT / "custom"


def test_cli_entries_are_marked_with_their_source(tmp_path):
    script = (
        "import sys, asyncio\n"
        "from app.cli import main\n"
        "from app.db.session import Database\n"
        "from app.db.base import Base\n"
        "import app.cli as cli\n"
        f"url = 'sqlite+aiosqlite:///{tmp_path / 'cli.db'}'\n"
        "async def init():\n"
        "    db = Database(url)\n"
        "    async with db.engine.begin() as c:\n"
        "        await c.run_sync(Base.metadata.create_all)\n"
        "    await db.dispose()\n"
        "asyncio.run(init())\n"
        "cli.Database = lambda _: Database(url)\n"
        "sys.argv = ['cli', 'create-admin', '--email', 'cli@example.com', '--password', 'Passw0rd-long!']\n"
        "main()\n"
    )
    env = {
        "PYTHONPATH": str(PROJECT_ROOT),
        "LOG_DIR": str(tmp_path / "cli-logs"),
        "DB_HOST": "x",
        "DB_USER": "x",
        "DB_PASSWD": "x",
        "DATABASE": "x",
        "JWT_SECRET": "j" * 40,
        "API_KEY_PEPPER": "p" * 40,
    }
    subprocess.run([sys.executable, "-c", script], env=env, cwd=tmp_path, check=True, capture_output=True)  # noqa: S603
    written = list((tmp_path / "cli-logs" / "users" / "audit").glob("*.jsonl"))
    assert written and '"source":"cli"' in written[0].read_text() and '"request_id":"cli-' in written[0].read_text()
