from app.logstore.pipeline import get_pipeline
from tests.conftest import PASSWORD, make_user


async def test_search_page_expand_and_tail(app, client, admin):
    for i in range(3):
        await client.post("/api/v1/auth/login", json={"email": f"ghost{i}@example.com", "password": "nope"})
    params = {"section": "auth", "kind": "audit", "action": "auth.login_failed", "limit": 2}
    first = (await client.get("/api/v1/admin/logs", headers=admin, params=params)).json()
    assert [r["level"] for r in first["items"]] == ["warning", "warning"] and "details" not in first["items"][0]
    older = (
        await client.get("/api/v1/admin/logs", headers=admin, params={**params, "cursor": first["next_cursor"]})
    ).json()
    assert len(older["items"]) == 1 and older["next_cursor"] is None
    entry = (await client.get(f"/api/v1/admin/logs/entries/{older['items'][0]['id']}", headers=admin)).json()
    assert entry["details"]["email"] == "ghost0@example.com"

    await client.post("/api/v1/auth/login", json={"email": "fresh@example.com", "password": "nope"})
    get_pipeline().flush()
    tail = await client.get("/api/v1/admin/logs/tail", headers=admin, params={**params, "after": first["tail_cursor"]})
    assert len(tail.json()["items"]) == 1
    query = {"q": "details.email:fresh@example.com"}
    assert len((await client.get("/api/v1/admin/logs", headers=admin, params=query)).json()["items"]) == 1


async def test_invalid_input_is_rejected(client, admin):
    for params, code in (
        ({"q": "bogus:1"}, "invalid_query"),
        ({"cursor": "zzz"}, "invalid_cursor"),
        ({"section": "../etc"}, "validation_error"),
        ({"limit": 1000}, "validation_error"),
    ):
        response = await client.get("/api/v1/admin/logs", headers=admin, params=params)
        assert response.status_code == 422 and response.json()["error"]["code"] == code, params
    missing = await client.get("/api/v1/admin/logs/entries/abc", headers=admin)
    assert missing.status_code == 404


async def test_logs_are_admin_only(client, staff):
    _, headers = staff
    for path in ("", "/tail?after=a", "/sections", "/entries/a"):
        assert (await client.get(f"/api/v1/admin/logs{path}", headers=headers)).status_code == 403
    assert (await client.get("/api/v1/admin/logs")).status_code == 401


async def test_overview_reports_health(client, admin):
    body = (await client.get("/api/v1/admin/logs/sections", headers=admin)).json()
    assert body["health"]["healthy"] and "auth" in body["sections"] and body["kinds"] == ["audit", "app", "access"]


async def test_portal_viewer_escapes_content_and_pages(app, client):
    await make_user(app, "admin@example.com", "admin")
    await client.post("/portal/login", data={"email": "admin@example.com", "password": PASSWORD})
    for i in range(60):
        await client.get(f"/missing-{i}")
    await client.get("/<script>alert(1)</script>")
    get_pipeline().flush()
    results = await client.get("/portal/logs/results", params={"kind": "access", "live": "true"})
    assert "<script>alert" not in results.text and "&lt;script&gt;" in results.text
    assert 'id="log-poll"' in results.text and "Load older" in results.text
    row = results.text.split('hx-get="/portal/logs/entry/')[1].split('"')[0]
    entry = await client.get(f"/portal/logs/entry/{row}")
    assert entry.status_code == 200 and "Show everything for this request" in entry.text
    cursor = results.text.split('"cursor": "')[1].split('"')[0]
    more = await client.get("/portal/logs/results", params={"kind": "access", "cursor": cursor})
    assert 'hx-swap-oob="beforeend:#log-rows"' in more.text
    after = results.text.split('"after": "')[1].split('"')[0]
    tail = await client.get("/portal/logs/tail", params={"kind": "access", "after": after})
    assert tail.status_code == 200 and 'id="log-poll"' in tail.text
    bad = await client.get("/portal/logs/results", params={"q": '"open'}, headers={"HX-Request": "true"})
    assert bad.headers["HX-Retarget"] == "#flash"
    ollama = await client.get("/portal/logs/results", params={"preset": "ollama", "section": "auth"})
    assert ollama.status_code == 200 and "auth/" not in ollama.text
    page = await client.get("/portal/logs", params={"request_id": "abc", "range": "all"})
    assert 'value="abc"' in page.text


async def test_portal_log_rows_name_the_actor(client, admin):
    get_pipeline().flush()
    page = await client.get("/portal/logs/results", headers=admin, params={"action": "auth.login"})
    assert "<strong>admin@example.com</strong>" in page.text
