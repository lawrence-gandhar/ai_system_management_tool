from app.main import create_app
from tests.conftest import PASSWORD, make_user


async def test_security_headers_present(client):
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store" and response.headers["x-request-id"]


async def test_oversized_body_rejected_before_auth(client):
    response = await client.post(
        "/api/v1/stt", content=b"x" * (6 * 1024 * 1024), headers={"Content-Type": "application/octet-stream"}
    )
    assert response.status_code == 413


async def test_validation_errors_do_not_echo_input(app, client):
    await make_user(app, "a@example.com")
    response = await client.post("/api/v1/auth/login", json={"email": "not-an-email", "password": PASSWORD})
    assert response.status_code == 422 and PASSWORD not in response.text and "input" not in response.text


async def test_unhandled_errors_do_not_leak(app, client, admin, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("db password is hunter2")

    monkeypatch.setattr("app.modules.users.service.list_users", broken)
    from httpx import ASGITransport, AsyncClient

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as safe:
        response = await safe.get("/api/v1/admin/users", headers=admin)
    assert response.status_code == 500 and "hunter2" not in response.text
    assert response.json()["error"]["code"] == "internal_error"


async def test_docs_disabled_by_default(client):
    assert (await client.get("/docs")).status_code == 404
    assert (await client.get("/openapi.json")).status_code == 404


async def test_wildcard_cors_rejected(settings):
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        settings.model_validate({**settings.model_dump(), "cors_origins": ["*"]})


async def test_app_runs_without_any_plugins(settings, tmp_path):
    from httpx import ASGITransport, AsyncClient

    from app.db.base import Base
    from app.db.session import Database

    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'bare.db'}")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    bare = create_app(settings, plugin_factories={}, database=db)
    async with (
        bare.router.lifespan_context(bare),
        AsyncClient(transport=ASGITransport(app=bare), base_url="http://test") as http,
    ):
        assert (await http.get("/api/v1/health")).status_code == 200
        assert (await http.post("/api/v1/tts", json={"text": "x"})).status_code == 404


async def test_root_redirects_to_portal(client):
    response = await client.get("/", follow_redirects=False)
    assert response.status_code == 307 and response.headers["location"] == "/portal/"
