import re

import pytest

from tests.conftest import PASSWORD, add_model, make_user, start_model


async def _portal_login(client, email: str, password: str = PASSWORD):
    response = await client.post("/portal/login", data={"email": email, "password": password}, follow_redirects=False)
    return response


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies["csrf_token"], "HX-Request": "true"}


async def test_unauthenticated_pages_redirect_to_login(client):
    for path in ["/portal/", "/portal/keys", "/portal/models", "/portal/users"]:
        response = await client.get(path, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/portal/login", path
    htmx = await client.get("/portal/models/table", headers={"HX-Request": "true"}, follow_redirects=False)
    assert htmx.headers["HX-Redirect"] == "/portal/login"


async def test_login_form(app, client):
    await make_user(app, "a@example.com")
    bad = await _portal_login(client, "a@example.com", "wrong-password")
    assert bad.status_code == 200 and "invalid email or password" in bad.text
    ok = await _portal_login(client, "a@example.com")
    assert ok.status_code == 303 and ok.headers["location"] == "/portal/"
    assert client.cookies["access_token"] and client.cookies["csrf_token"]
    page = await client.get("/portal/")
    assert page.status_code == 200 and "Your usage" in page.text


async def test_forced_password_change_redirects(app, client):
    await make_user(app, "a@example.com", must_change=True)
    response = await _portal_login(client, "a@example.com")
    assert response.headers["location"] == "/portal/password"
    assert (await client.get("/portal/", follow_redirects=False)).headers["location"] == "/portal/password"
    changed = await client.post(
        "/portal/password",
        data={"current_password": PASSWORD, "new_password": "Another-long-pass-1"},
        headers=_csrf(client),
    )
    assert changed.headers["HX-Redirect"] == "/portal/"
    assert (await client.get("/portal/")).status_code == 200


async def test_staff_cannot_open_admin_pages(app, client):
    await make_user(app, "s@example.com")
    await _portal_login(client, "s@example.com")
    for path in [
        "/portal/models",
        "/portal/users",
        "/portal/analytics",
        "/portal/logs",
        "/portal/logs/results",
        "/portal/plugins",
        "/portal/system",
        "/portal/system/resources",
    ]:
        response = await client.get(path)
        assert response.status_code == 403 and "admin role required" in response.text, path
        assert "Back to the dashboard" in response.text and "Models</h1>" not in response.text, path
    assert 'href="/portal/users"' not in (await client.get("/portal/")).text


async def test_admin_pages_render(app, client):
    await make_user(app, "admin@example.com", "admin")
    await _portal_login(client, "admin@example.com")
    await add_model(app, "qwen3:4b", "llm")
    paths = [
        "/portal/",
        "/portal/keys",
        "/portal/playground",
        "/portal/models",
        "/portal/models/table",
        "/portal/users",
        "/portal/users/table",
        "/portal/analytics",
        "/portal/analytics/summary",
        "/portal/analytics/logs",
        "/portal/logs",
        "/portal/logs/results",
        "/portal/ollama",
        "/portal/plugins",
    ]
    for path in paths:
        response = await client.get(path)
        assert response.status_code == 200, path
    assert "qwen3:4b" in (await client.get("/portal/models/table")).text
    assert "tts" in (await client.get("/portal/plugins")).text


async def test_user_detail_and_actions(app, client):
    await make_user(app, "admin@example.com", "admin")
    target = await make_user(app, "t@example.com", grants=())
    await add_model(app, "qwen3:4b", "llm")
    await _portal_login(client, "admin@example.com")
    assert "t@example.com" in (await client.get(f"/portal/users/{target.id}")).text
    grants = await client.post(
        f"/portal/users/{target.id}/grants",
        data={"svc_llm": "on", "all_llm": "on", "svc_tts": "on"},
        headers=_csrf(client),
    )
    assert "Access updated" in grants.text
    quotas = await client.post(
        f"/portal/users/{target.id}/quotas",
        data={"unit_llm": "tokens", "limit_llm": "500", "limit_tts": ""},
        headers=_csrf(client),
    )
    assert "Quotas updated" in quotas.text
    bad = await client.post(
        f"/portal/users/{target.id}/quotas", data={"unit_llm": "characters", "limit_llm": "5"}, headers=_csrf(client)
    )
    assert bad.headers["HX-Retarget"] == "#flash" and "not valid" in bad.text


async def test_htmx_actions_require_csrf(app, client):
    await make_user(app, "a@example.com")
    await _portal_login(client, "a@example.com")
    response = await client.post(
        "/portal/keys", data={"name": "k", "service": "llm", "model_ids": "1"}, headers={"HX-Request": "true"}
    )
    assert "CSRF" in response.text


async def test_key_creation_flow_keeps_secret_masked_until_revealed(app, client):
    await make_user(app, "a@example.com")
    await _portal_login(client, "a@example.com")
    model_id = await start_model(app, "llm")
    page = (await client.get("/portal/keys")).text
    assert "data-key-form" in page and "qwen3:4b" in page and 'name="services"' not in page
    created = await client.post(
        "/portal/keys", data={"name": "ci", "service": "llm", "model_ids": [model_id]}, headers=_csrf(client)
    )
    secret = re.search(r"vk_[0-9a-f]{8}_[\w-]+", created.text).group(0)
    assert "eye button" in created.text
    listing = (await client.get("/portal/keys")).text
    assert secret not in listing and "data-key-toggle" in listing
    key_id = re.search(r"/portal/keys/([0-9a-f-]{36})/reveal", listing).group(1)
    revealed = await client.get(f"/portal/keys/{key_id}/reveal")
    assert revealed.json() == {"key": secret} and revealed.headers["cache-control"] == "no-store"


async def test_revoked_key_can_be_deleted_from_the_portal(app, client):
    await make_user(app, "a@example.com")
    await _portal_login(client, "a@example.com")
    model_id = await start_model(app, "llm")
    created = await client.post(
        "/portal/keys", data={"name": "ci", "service": "llm", "model_ids": [model_id]}, headers=_csrf(client)
    )
    assert "Delete</button>" not in created.text
    assert 'hx-delete="/portal/keys/' in (await client.get("/portal/keys")).text
    key_id = re.search(r"/portal/keys/([0-9a-f-]{36})", created.text).group(1)
    revoked = await client.delete(f"/portal/keys/{key_id}", headers=_csrf(client))
    assert "Delete</button>" in revoked.text
    deleted = await client.delete(f"/portal/keys/{key_id}/permanent", headers=_csrf(client))
    assert "No keys yet" in deleted.text


async def test_output_is_escaped(app, client):
    await make_user(app, "admin@example.com", "admin")
    async with app.state.db.session() as session:
        from app.modules.users.service import create_user

        await create_user(
            session, None, email="x@example.com", full_name="<script>alert(1)</script>", role="staff", password=PASSWORD
        )
    await _portal_login(client, "admin@example.com")
    listing = await client.get("/portal/users/table", params={"q": "x@"})
    assert "<script>alert(1)</script>" not in listing.text
    page = await client.get("/portal/users/table")
    assert "<script>" not in page.text


@pytest.mark.parametrize(
    "asset",
    ["css/portal.css", "js/portal.js", "img/icons.svg", "vendor/htmx.min.js", "vendor/chart.umd.min.js"],
)
async def test_static_assets_served(client, asset):
    response = await client.get(f"/portal/static/{asset}")
    assert response.status_code == 200 and "content-security-policy" in response.headers


async def test_pages_have_no_inline_scripts_or_styles(app, client):
    await make_user(app, "admin@example.com", "admin")
    await _portal_login(client, "admin@example.com")
    for path in [
        "/portal/",
        "/portal/models",
        "/portal/users",
        "/portal/analytics",
        "/portal/system",
        "/portal/playground",
        "/portal/keys",
    ]:
        html = (await client.get(path)).text
        assert not re.search(r"<script(?![^>]*\bsrc=)", html), path
        assert " style=" not in html and "onclick=" not in html, path


async def test_menu_is_a_sidebar_grouped_by_role(app, client):
    await make_user(app, "s@example.com")
    await _portal_login(client, "s@example.com")
    staff_page = (await client.get("/portal/")).text
    assert '<aside class="sidebar">' in staff_page and "Workspace" in staff_page
    assert "Administration" not in staff_page and "/portal/models" not in staff_page
    client.cookies.clear()
    await make_user(app, "admin@example.com", "admin")
    await _portal_login(client, "admin@example.com")
    admin_page = (await client.get("/portal/users")).text
    assert "Administration" in admin_page and 'href="/portal/users" aria-current="page"' in admin_page
    assert "<aside" not in (await client.get("/portal/login")).text


async def test_system_page_and_partials_render(app, client):
    await make_user(app, "admin@example.com", "admin")
    await add_model(app, "qwen3:4b", "llm")
    await _portal_login(client, "admin@example.com")
    page = await client.get("/portal/system")
    assert page.status_code == 200 and 'href="/portal/system" aria-current="page"' in page.text
    resources = (await client.get("/portal/system/resources")).text
    assert "Memory pressure" in resources and "CPU" in resources and "Storage" in resources
    assert "qwen3:4b" in (await client.get("/portal/system/models")).text
    usage = await client.get("/portal/system/usage", params={"days": 7})
    assert usage.status_code == 200 and "Active users" in usage.text
    assert "Memory" in (await client.get("/portal/system/summary")).text
    assert "System health" in (await client.get("/portal/")).text


async def test_system_nav_hidden_from_staff(app, client):
    await make_user(app, "s@example.com")
    await _portal_login(client, "s@example.com")
    assert "/portal/system" not in (await client.get("/portal/")).text


async def test_models_page_uses_json_catalog_and_table_shows_repository_and_exact_size(app, client):
    await make_user(app, "admin@example.com", "admin")
    await add_model(app, "voice", "tts", repository_url="https://huggingface.co/org/tts-model")
    runtime = app.state.plugins.loaded["tts"].instance.runtime
    files = runtime.settings.models_dir / "tts" / "org" / "tts-model"
    files.mkdir(parents=True)
    (files / "weights.bin").write_bytes(b"x" * 1234)
    await _portal_login(client, "admin@example.com")
    page = (await client.get("/portal/models")).text
    assert "data-repository" in page and "kokoro-82m-bf16" in page
    table = (await client.get("/portal/models/table")).text
    assert "huggingface.co/org/tts-model" in table and "1,234 bytes" in table


async def test_app_name_is_configurable_and_shown(app, client):
    assert "AI System Management Portal" in (await client.get("/portal/login")).text
    await make_user(app, "a@example.com")
    await _portal_login(client, "a@example.com")
    page = (await client.get("/portal/")).text
    assert "AI System Management Portal" in page and "Voice Platform" not in page


async def test_theme_is_always_dark(app, client):
    await make_user(app, "a@example.com")
    await _portal_login(client, "a@example.com")
    for path in ("/portal/login", "/portal/"):
        html = (await client.get(path)).text
        assert 'name="color-scheme" content="dark"' in html and "data-theme" not in html and "theme.js" not in html
    css = (await client.get("/portal/static/css/portal.css")).text
    assert "prefers-color-scheme" not in css and "data-theme" not in css


async def test_project_pages(app, client):
    await make_user(app, "owner@example.com")
    await make_user(app, "peer@example.com")
    assert (await client.get("/portal/projects", follow_redirects=False)).headers["location"] == "/portal/login"
    await _portal_login(client, "owner@example.com")
    assert 'href="/portal/projects" aria-current="page"' in (await client.get("/portal/projects")).text

    form = {"name": "Voice bot", "github_url": "https://github.com/acme/voice-bot", "description": ""}
    assert (await client.post("/portal/projects", data=form)).status_code != 200
    bad = await client.post("/portal/projects", data={**form, "github_url": "https://x.test/a/b"}, headers=_csrf(client))
    assert bad.headers["HX-Retarget"] == "#flash" and "github_url" in bad.text
    created = await client.post("/portal/projects", data=form, headers=_csrf(client))
    url = created.headers["HX-Redirect"]
    assert "Voice bot" in (await client.get("/portal/projects/table")).text

    added = await client.post(
        f"{url}/readmes",
        data={"filename": "README.md", "content": "\n# Title\n<script>x</script>\n</textarea>"},
        headers=_csrf(client),
    )
    readme_url = added.headers["HX-Redirect"]
    page = (await client.get(readme_url)).text
    assert "<h1>Title</h1>" in page and "<script>x" not in page and 'name="version" value="1"' in page
    assert 'href="/portal/projects" aria-current="page"' in page
    saved = await client.post(readme_url, data={"content": "# Two", "version": "1"}, headers=_csrf(client))
    assert saved.headers["HX-Redirect"] == readme_url
    uploaded = await client.post(
        f"{url}/readmes/upload", files={"file": ("UP.md", b"# Up", "text/markdown")}, headers=_csrf(client)
    )
    assert uploaded.headers["HX-Redirect"].startswith(f"{url}/readmes/")

    shared = await client.post(
        f"{url}/members", data={"email": "peer@example.com", "permission": "view"}, headers=_csrf(client)
    )
    assert "peer@example.com" in shared.text and "can view" in shared.text
    visibility = await client.post(f"{url}/visibility", data={"visibility": "staff"}, headers=_csrf(client))
    assert "Visibility updated" in visibility.text
    details = await client.post(f"{url}/details", data={**form, "name": "Renamed"}, headers=_csrf(client))
    assert details.headers["HX-Redirect"] == url
    owner_page = (await client.get(url)).text
    assert "Sharing" in owner_page and "Delete project" in owner_page and "Renamed" in owner_page
    assert "<h1>Two</h1>" in owner_page and "<h1>Up</h1>" not in owner_page
    assert not re.search(r"<script(?![^>]*\bsrc=)|\sstyle=|\son\w+=", owner_page)

    client.cookies.clear()
    await _portal_login(client, "peer@example.com")
    for path in [url, readme_url]:
        view = (await client.get(path)).text
        assert "hx-post=\"/portal/projects" not in view and "Delete" not in view, path
    refused = await client.delete(url, headers=_csrf(client))
    assert "manage access" in refused.text

    client.cookies.clear()
    await _portal_login(client, "owner@example.com")
    gone = await client.delete(readme_url, headers=_csrf(client))
    assert gone.headers["HX-Redirect"] == url
    deleted = await client.delete(url, headers=_csrf(client))
    assert deleted.headers["HX-Redirect"] == "/portal/projects"
    assert (await client.get(url)).status_code == 404


async def test_reveal_errors_are_json_when_requested(app, client):
    await make_user(app, "a@example.com")
    await _portal_login(client, "a@example.com")
    response = await client.get(
        "/portal/keys/00000000-0000-0000-0000-000000000000/reveal", headers={"Accept": "application/json"}
    )
    assert response.status_code == 404 and response.json()["error"]["message"] == "API key not found"


def test_compact_counts():
    from portal_ui.rendering import compact

    assert [compact(n) for n in (None, 999, 1000, 1519, 1_311_060, 999_949, 999_950, 2_500_000_000, -1500)] == [
        "0", "999", "1K", "1.5K", "1.3M", "999.9K", "1M", "2.5B", "-1.5K",
    ]
