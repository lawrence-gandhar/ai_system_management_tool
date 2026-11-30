import httpx
import pytest
import respx
from sqlalchemy import func, select

from app.db.models import ProjectMember, ProjectReadme
from app.modules.projects import markdown
from app.modules.projects.github import parse_repo_url
from tests.conftest import login, make_user

BASE = "/api/v1/projects"
REPO = "https://github.com/acme/voice-bot"
README_API = "https://api.github.com/repos/acme/voice-bot/readme"


async def _create(client, headers, name: str = "Voice bot", **body) -> dict:
    response = await client.post(BASE, headers=headers, json={"name": name, "github_url": REPO, **body})
    assert response.status_code == 201, response.text
    return response.json()


async def _person(app, client, email: str):
    user = await make_user(app, email)
    return user, await login(client, email)


async def _share(client, headers, project_id: str, email: str, permission: str):
    return await client.put(
        f"{BASE}/{project_id}/members", headers=headers, json={"email": email, "permission": permission}
    )


async def _ids(client, headers, scope: str = "all") -> set[str]:
    response = await client.get(BASE, headers=headers, params={"scope": scope})
    return {p["id"] for p in response.json()["items"]}


def _code(response) -> str:
    return response.json()["error"]["code"]


async def test_create_normalises_the_repository_url(client, staff):
    user, headers = staff
    project = await _create(client, headers, github_url="https://GitHub.com/acme/voice-bot.git/")
    assert project["github_url"] == REPO and project["visibility"] == "private" and project["access"] == "manage"
    assert project["owner_id"] == str(user.id) and project["owner_email"] == "staff@example.com"


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/a/b",
        "https://gitlab.com/a/b",
        "https://github.com.evil.test/a/b",
        "https://user:pass@github.com/a/b",
        "https://github.com:8443/a/b",
        "https://github.com/a",
        "https://github.com/a/b/tree/main",
        "https://github.com/a/b?x=1",
        "https://github.com/a/b#readme",
        "https://github.com/a/..",
        "https://github.com/a/b c",
        "https://github.com//b",
        "javascript:alert(1)",
    ],
)
async def test_invalid_repository_urls_are_rejected(client, staff, url):
    with pytest.raises(ValueError):
        parse_repo_url(url)
    response = await client.post(BASE, headers=staff[1], json={"name": "x", "github_url": url})
    assert response.status_code == 422, url


async def test_names_are_unique_per_owner(app, client, staff):
    _, headers = staff
    await _create(client, headers)
    second = await _create(client, headers, "Other")
    duplicate = await client.post(BASE, headers=headers, json={"name": "Voice bot", "github_url": REPO})
    renamed = await client.patch(f"{BASE}/{second['id']}", headers=headers, json={"name": "Voice bot"})
    assert duplicate.status_code == 409 and renamed.status_code == 409 and _code(renamed) == "project_exists"
    _, other = await _person(app, client, "other@example.com")
    await _create(client, other)


async def test_private_projects_are_hidden_from_others(app, client, staff):
    project = await _create(client, staff[1])
    _, other = await _person(app, client, "other@example.com")
    url = f"{BASE}/{project['id']}"
    assert await _ids(client, other) == set()
    for response in [
        await client.get(url, headers=other),
        await client.patch(url, headers=other, json={"name": "x"}),
        await client.delete(url, headers=other),
        await client.get(f"{url}/readmes", headers=other),
        await client.get(f"{url}/members", headers=other),
        await _share(client, other, project["id"], "other@example.com", "edit"),
    ]:
        assert response.status_code == 404 and _code(response) == "project_not_found"


async def test_view_and_edit_members(app, client, staff):
    _, owner = staff
    project = await _create(client, owner)
    url = f"{BASE}/{project['id']}"
    viewer_user, viewer = await _person(app, client, "viewer@example.com")
    _, editor = await _person(app, client, "editor@example.com")
    await _share(client, owner, project["id"], "VIEWER@example.com", "view")
    shared = await _share(client, owner, project["id"], "editor@example.com", "edit")
    assert [(m["email"], m["permission"]) for m in shared.json()] == [
        ("editor@example.com", "edit"),
        ("viewer@example.com", "view"),
    ]

    assert (await client.get(url, headers=viewer)).json()["access"] == "view"
    assert await _ids(client, viewer, "shared") == {project["id"]}
    assert await _ids(client, viewer, "mine") == set()
    assert (await client.patch(url, headers=viewer, json={"name": "x"})).status_code == 403
    readme = {"filename": "NOTES.md", "content": "# hi"}
    assert (await client.post(f"{url}/readmes", headers=viewer, json=readme)).status_code == 403

    assert (await client.patch(url, headers=editor, json={"description": "d"})).json()["access"] == "edit"
    assert (await client.post(f"{url}/readmes", headers=editor, json=readme)).status_code == 201
    for response in [
        await client.patch(url, headers=editor, json={"visibility": "staff"}),
        await client.delete(url, headers=editor),
        await client.get(f"{url}/members", headers=editor),
        await _share(client, editor, project["id"], "viewer@example.com", "edit"),
    ]:
        assert response.status_code == 403 and _code(response) == "project_forbidden"

    await _share(client, owner, project["id"], "viewer@example.com", "edit")
    assert (await client.get(url, headers=viewer)).json()["access"] == "edit"
    removed = await client.delete(f"{url}/members/{viewer_user.id}", headers=owner)
    assert [m["email"] for m in removed.json()] == ["editor@example.com"]
    assert (await client.get(url, headers=viewer)).status_code == 404
    assert (await client.delete(f"{url}/members/{viewer_user.id}", headers=owner)).status_code == 404


async def test_staff_visibility_is_read_only(app, client, staff):
    _, owner = staff
    project = await _create(client, owner)
    url = f"{BASE}/{project['id']}"
    _, other = await _person(app, client, "other@example.com")
    assert (await client.patch(url, headers=owner, json={"visibility": "staff"})).status_code == 200
    assert (await client.get(url, headers=other)).json()["access"] == "view"
    assert await _ids(client, other) == await _ids(client, other, "shared") == {project["id"]}
    assert await _ids(client, owner, "shared") == set()
    assert (await client.patch(url, headers=other, json={"name": "x"})).status_code == 403
    await client.patch(url, headers=owner, json={"visibility": "private"})
    assert (await client.get(url, headers=other)).status_code == 404


async def test_admin_has_full_access(client, staff, admin):
    project = await _create(client, staff[1])
    url = f"{BASE}/{project['id']}"
    assert await _ids(client, admin) == {project["id"]}
    assert await _ids(client, admin, "shared") == set()
    updated = await client.patch(url, headers=admin, json={"visibility": "staff"})
    assert updated.json()["access"] == "manage"
    assert (await client.delete(url, headers=admin)).status_code == 204
    assert (await client.get(url, headers=staff[1])).status_code == 404


async def test_search_and_pagination(client, staff):
    _, headers = staff
    await _create(client, headers, "Alpha", description="speech 100%")
    await _create(client, headers, "Beta")
    found = await client.get(BASE, headers=headers, params={"q": "100%"})
    assert [p["name"] for p in found.json()["items"]] == ["Alpha"]
    assert (await client.get(BASE, headers=headers, params={"q": "_"})).json()["total"] == 0
    page = (await client.get(BASE, headers=headers, params={"size": 1, "page": 2})).json()
    assert page["total"] == 2 and len(page["items"]) == 1


async def test_sharing_rejects_unknown_inactive_deleted_and_owner(app, client, staff, admin):
    _, owner = staff
    project = await _create(client, owner)
    gone, _ = await _person(app, client, "gone@example.com")
    idle, _ = await _person(app, client, "idle@example.com")
    deleted = await client.delete(f"/api/v1/admin/users/{gone.id}", headers=admin, params={"mode": "soft"})
    assert deleted.status_code == 204
    await client.patch(f"/api/v1/admin/users/{idle.id}", headers=admin, json={"is_active": False})
    for email in ["nobody@example.com", "gone@example.com", "idle@example.com"]:
        response = await _share(client, owner, project["id"], email, "view")
        assert response.status_code == 404 and _code(response) == "user_not_found", email
    own = await _share(client, owner, project["id"], "staff@example.com", "view")
    assert own.status_code == 409 and _code(own) == "owner_member"


async def test_deleting_a_project_removes_readmes_and_sharing(app, client, staff):
    _, owner = staff
    project = await _create(client, owner)
    await _person(app, client, "other@example.com")
    await _share(client, owner, project["id"], "other@example.com", "view")
    await client.post(f"{BASE}/{project['id']}/readmes", headers=owner, json={"filename": "a.md", "content": "a"})
    assert (await client.delete(f"{BASE}/{project['id']}", headers=owner)).status_code == 204
    async with app.state.db.session() as session:
        assert await session.scalar(select(func.count()).select_from(ProjectMember)) == 0
        assert await session.scalar(select(func.count()).select_from(ProjectReadme)) == 0


async def test_sessions_only(client, staff):
    assert (await client.get(BASE)).status_code == 401
    response = await client.get(BASE, headers={"Authorization": "Bearer vk_abc_def"})
    assert response.status_code == 401 and _code(response) == "api_key_not_allowed"


async def test_readme_lifecycle_and_stale_versions(client, staff):
    _, headers = staff
    project = await _create(client, headers)
    url = f"{BASE}/{project['id']}/readmes"
    created = await client.post(url, headers=headers, json={"filename": "SETUP.md", "content": "a\r\nb"})
    readme = created.json()
    assert created.status_code == 201 and readme["content"] == "a\nb" and readme["version"] == 1
    clash = await client.post(url, headers=headers, json={"filename": "setup.MD", "content": "x"})
    assert clash.status_code == 409 and _code(clash) == "readme_exists"

    listed = (await client.get(url, headers=headers)).json()
    assert [r["filename"] for r in listed] == ["SETUP.md"] and "content" not in listed[0]
    one = f"{url}/{readme['id']}"
    updated = await client.put(one, headers=headers, json={"content": "new", "version": 1})
    assert updated.json()["version"] == 2
    stale = await client.put(one, headers=headers, json={"content": "lost", "version": 1})
    assert stale.status_code == 409 and _code(stale) == "readme_conflict"
    assert (await client.get(one, headers=headers)).json()["content"] == "new"
    assert (await client.delete(one, headers=headers)).status_code == 204
    assert (await client.get(one, headers=headers)).status_code == 404


async def test_readmes_are_scoped_to_their_project(app, client, staff):
    _, owner = staff
    secret = await _create(client, owner, "Secret")
    readme = await client.post(
        f"{BASE}/{secret['id']}/readmes", headers=owner, json={"filename": "a.md", "content": "a"}
    )
    _, other = await _person(app, client, "other@example.com")
    mine = await _create(client, other)
    response = await client.get(f"{BASE}/{mine['id']}/readmes/{readme.json()['id']}", headers=other)
    assert response.status_code == 404 and _code(response) == "readme_not_found"


@pytest.mark.parametrize(
    ("filename", "content", "status"),
    [
        ("../a.md", "x", 422),
        ("a.txt", "x", 422),
        ("a.md", "   ", 422),
        ("a.md", "a\x00b", 422),
        ("a.md", "é" * 600, 413),
    ],
)
async def test_readme_content_limits(app, client, staff, filename, content, status):
    app.state.settings.readme_max_kb = 1
    project = await _create(client, staff[1])
    response = await client.post(
        f"{BASE}/{project['id']}/readmes", headers=staff[1], json={"filename": filename, "content": content}
    )
    assert response.status_code == status, response.text


async def test_readme_count_is_capped(client, staff, monkeypatch):
    monkeypatch.setattr("app.modules.projects.readmes.MAX_READMES", 1)
    url = f"{BASE}/{(await _create(client, staff[1]))['id']}/readmes"
    await client.post(url, headers=staff[1], json={"filename": "a.md", "content": "a"})
    response = await client.post(url, headers=staff[1], json={"filename": "b.md", "content": "b"})
    assert response.status_code == 409 and _code(response) == "too_many_readmes"


async def test_upload(app, client, staff):
    app.state.settings.readme_max_kb = 1
    url = f"{BASE}/{(await _create(client, staff[1]))['id']}/readmes/upload"

    async def upload(name: str, data: bytes):
        return await client.post(url, headers=staff[1], files={"file": (name, data, "text/markdown")})

    ok = await upload("Guide.markdown", b"\xef\xbb\xbf# Guide")
    assert ok.status_code == 201 and ok.json()["content"] == "# Guide" and ok.json()["source"] == "upload"
    assert (await upload("a.exe", b"x")).status_code == 415
    assert (await upload("a.md", b"\xff\xfe\x00")).status_code == 415
    assert (await upload("a.md", b"")).status_code == 422
    assert (await upload("a.md", b"x" * 1025)).status_code == 413


@respx.mock
async def test_import_creates_then_replaces_only_when_asked(client, staff):
    route = respx.get(README_API).mock(return_value=httpx.Response(200, content=b"# From GitHub"))
    url = f"{BASE}/{(await _create(client, staff[1]))['id']}/readmes/import"
    first = await client.post(url, headers=staff[1], json={})
    assert first.status_code == 200, first.text
    assert first.json()["filename"] == "README.md" and first.json()["source"] == "github"
    assert "authorization" not in route.calls.last.request.headers

    refused = await client.post(url, headers=staff[1], json={})
    assert refused.status_code == 409 and route.call_count == 1
    route.mock(return_value=httpx.Response(200, content=b"# Changed"))
    replaced = await client.post(url, headers=staff[1], json={"overwrite": True})
    assert replaced.json()["id"] == first.json()["id"]
    assert replaced.json()["content"] == "# Changed" and replaced.json()["version"] == 2


@pytest.mark.parametrize(
    ("reply", "status", "code"),
    [
        (httpx.Response(404), 404, "github_readme_not_found"),
        (httpx.Response(403, headers={"x-ratelimit-remaining": "0"}), 429, "github_rate_limited"),
        (httpx.Response(429), 429, "github_rate_limited"),
        (httpx.Response(500), 502, "github_unavailable"),
        (httpx.Response(301, headers={"location": "https://evil.test/readme"}), 502, "github_unavailable"),
        (httpx.Response(200, content=b"x" * 1025), 413, "readme_too_large"),
        (httpx.Response(200, content=b"\xff\xfe"), 415, "readme_encoding"),
        (httpx.ConnectError("down"), 502, "github_unavailable"),
    ],
)
async def test_import_failures(app, client, staff, reply, status, code):
    app.state.settings.readme_max_kb = 1
    url = f"{BASE}/{(await _create(client, staff[1]))['id']}/readmes/import"
    with respx.mock:
        mock = respx.get(README_API)
        mock.mock(side_effect=reply) if isinstance(reply, Exception) else mock.mock(return_value=reply)
        response = await client.post(url, headers=staff[1], json={})
    assert response.status_code == status and _code(response) == code, response.text


@respx.mock
async def test_import_follows_renamed_repositories(client, staff):
    moved = "https://api.github.com/repositories/42/readme"
    respx.get(README_API).mock(return_value=httpx.Response(301, headers={"location": moved}))
    respx.get(moved).mock(return_value=httpx.Response(200, content=b"# Moved"))
    url = f"{BASE}/{(await _create(client, staff[1]))['id']}/readmes/import"
    assert (await client.post(url, headers=staff[1], json={})).json()["content"] == "# Moved"


@respx.mock
async def test_import_is_rate_limited(app, client, staff):
    app.state.settings.github_imports_per_minute = 1
    respx.get(README_API).mock(return_value=httpx.Response(200, content=b"# R"))
    url = f"{BASE}/{(await _create(client, staff[1]))['id']}/readmes/import"
    await client.post(url, headers=staff[1], json={})
    limited = await client.post(url, headers=staff[1], json={"overwrite": True})
    assert limited.status_code == 429 and limited.headers["Retry-After"]


async def test_changes_are_audited_without_readme_content(client, staff, admin):
    project = await _create(client, staff[1])
    await client.post(
        f"{BASE}/{project['id']}/readmes", headers=staff[1], json={"filename": "a.md", "content": "top-secret-body"}
    )
    from app.logstore.pipeline import get_pipeline

    get_pipeline().flush()
    response = await client.get("/api/v1/admin/audit", headers=admin)
    assert "project.created" in response.text and "project.readme_added" in response.text
    assert "top-secret-body" not in response.text


def test_markdown_escapes_html_and_unsafe_links():
    html = markdown.render(
        "<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\n"
        "[a](javascript:alert(1)) [b](data:text/html;base64,AAAA) [c](//evil.test) [d](docs/x.md)\n\n"
        '[e](https://example.com/"onmouseover="x)'
    )
    assert "<script" not in html and "<img" not in html
    assert 'href="javascript' not in html and 'href="data' not in html
    assert 'href="//evil' not in html and 'href="docs' not in html
    assert '"onmouseover' not in html


def test_markdown_links_images_and_tables():
    html = markdown.render(
        "# T\n\n[site](https://example.com) [top](#t)\n\n![logo](https://example.com/l.png)\n\n"
        "[![build](https://example.com/b.svg)](https://example.com/ci)\n\n| a |\n|:-:|\n| 1 |\n\n~~old~~"
    )
    assert '<a href="https://example.com" target="_blank" rel="noopener noreferrer">site</a>' in html
    assert '<a href="#t">top</a>' in html
    assert ">logo</a>" in html and "<img" not in html
    assert '<a href="https://example.com/ci" target="_blank" rel="noopener noreferrer">build</a>' in html
    assert "<table>" in html and "style=" not in html and "<s>old</s>" in html
