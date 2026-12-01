import asyncio
import os
import subprocess
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core.types import utcnow
from app.db.models import ProjectActivity, ProjectCommitDay
from app.modules.projects import git_history
from app.modules.projects.github import parse_repo_url
from tests.conftest import login, make_user

BASE = "/api/v1/projects"
OVERVIEW = "/api/v1/admin/project-activity"
REPO = "https://github.com/acme/voice-bot"


def _git(cwd, *args: str, email: str = "staff@example.com", name: str = "Staff", days_ago: int = 0) -> None:
    when = (utcnow() - timedelta(days=days_ago)).isoformat()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
        "GIT_COMMITTER_DATE": when,
    }
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)  # noqa: S603, S607


def _commit(repo, message: str, **author) -> None:
    _git(repo, "commit", "--allow-empty", "-m", message, **author)


class Remotes:
    """Local repositories standing in for GitHub; each address maps to one directory."""

    def __init__(self, root):
        self.root = root
        self.reads: list[str] = []

    def path(self, url: str):
        return self.root / url.rsplit("/", 1)[-1]

    def create(self, url: str = REPO):
        repo = self.path(url)
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        return repo

    def source(self, repository) -> str:
        self.reads.append(repository.url)
        return self.path(repository.url).as_uri()


@pytest.fixture
def remotes(tmp_path, monkeypatch) -> Remotes:
    root = tmp_path / "remotes"
    root.mkdir()
    remotes = Remotes(root)
    monkeypatch.setattr(git_history, "ALLOWED_PROTOCOLS", "file")
    monkeypatch.setattr(git_history, "clone_source", remotes.source)
    return remotes


@pytest.fixture
def history(remotes):
    """Two recent commits by staff, one old and one outsider commit on a branch, and a merge."""
    repo = remotes.create()
    _commit(repo, "old", days_ago=40)
    _commit(repo, "month", days_ago=20, email="STAFF@example.com")
    _git(repo, "checkout", "-q", "-b", "feature")
    _commit(repo, "branch", days_ago=2, email="outside@users.noreply.github.com", name="Outsider")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "today")
    _git(repo, "merge", "--no-ff", "-q", "-m", "merge", "feature")
    _git(repo, "checkout", "-q", "-b", "unmerged")
    _commit(repo, "unmerged", days_ago=1)
    return repo


async def _create(client, headers, name: str = "Voice bot", url: str = REPO) -> str:
    response = await client.post(BASE, headers=headers, json={"name": name, "github_url": url})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _refresh(client, headers, project_id: str):
    return await client.post(f"{BASE}/{project_id}/activity/refresh", headers=headers)


async def test_history_counts_non_merge_commits_on_every_branch(history):
    result = await git_history.fetch_history(parse_repo_url(REPO), git_bin="git", timeout_s=30, readme_max_bytes=1024)
    totals: dict[str, int] = {}
    for day in result.days:
        totals[day.email] = totals.get(day.email, 0) + day.commits
    assert totals == {"staff@example.com": 4, "outside@users.noreply.github.com": 1}
    assert result.last_commit_at.date() == utcnow().date()


async def test_empty_repository(remotes):
    remotes.create()
    result = await git_history.fetch_history(parse_repo_url(REPO), git_bin="git", timeout_s=30, readme_max_bytes=1024)
    assert list(result.days) == [] and result.last_commit_at is None


@pytest.mark.parametrize(
    ("git_bin", "timeout_s", "message"),
    [("git", 30, "could not|not found"), ("no-such-git", 30, "not available"), ("git", 0.000001, "too long")],
)
async def test_history_failures(remotes, git_bin, timeout_s, message):
    with pytest.raises(git_history.HistoryError, match=message):
        await git_history.fetch_history(
            parse_repo_url(REPO), git_bin=git_bin, timeout_s=timeout_s, readme_max_bytes=1024
        )


async def test_history_commit_cap(history, monkeypatch):
    monkeypatch.setattr(git_history, "MAX_COMMITS", 2)
    with pytest.raises(git_history.HistoryError, match="more than 2"):
        await git_history.fetch_history(parse_repo_url(REPO), git_bin="git", timeout_s=30, readme_max_bytes=1024)


@pytest.mark.parametrize(
    ("stderr", "message"),
    [
        ("fatal: unable to access: The requested URL returned error: 301", "moved"),
        ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", "public"),
        ("remote: Repository not found.", "public"),
        ("fatal: unable to access: Could not resolve host", "could not download"),
    ],
)
def test_clone_failure_messages(stderr, message):
    assert message in str(git_history._clone_failure(stderr))


def test_git_runs_isolated(monkeypatch):
    monkeypatch.setenv("GIT_ASKPASS", "/bin/leak")
    env = git_history._environment("/tmp/home")  # noqa: S108
    assert "GIT_ASKPASS" not in env and env["GIT_TERMINAL_PROMPT"] == "0" and env["GIT_ALLOW_PROTOCOL"] == "https"


async def test_totals_for_viewers_and_contributors_for_admins_only(app, client, staff, admin, history):
    _, owner = staff
    project = await _create(client, owner)
    url = f"{BASE}/{project}/activity"
    unread = (await client.get(url, headers=owner)).json()
    assert unread["commits_total"] is None and unread["contributors"] is None

    refreshed = await _refresh(client, owner, project)
    assert refreshed.status_code == 200, refreshed.text
    body = refreshed.json()
    assert (body["commits_total"], body["commits_7d"], body["commits_30d"]) == (5, 3, 4)
    assert body["error"] is None and body["contributors"] is None
    assert "outside@" not in refreshed.text

    seen = (await client.get(url, headers=admin)).json()["contributors"]
    assert [(c["email"], c["commits_total"], c["commits_7d"], c["commits_30d"]) for c in seen] == [
        ("staff@example.com", 4, 2, 3),
        ("outside@users.noreply.github.com", 1, 1, 1),
    ]
    assert seen[0]["user_id"] and seen[0]["name"] == "staff"
    assert seen[1]["user_id"] is None and seen[1]["name"] == "Outsider"
    assert (await client.get(OVERVIEW, headers=owner)).status_code == 403


async def test_refresh_access(app, client, staff, history):
    _, owner = staff
    project = await _create(client, owner)
    await make_user(app, "viewer@example.com")
    viewer = await login(client, "viewer@example.com")
    assert (await _refresh(client, viewer, project)).status_code == 404
    assert (await client.get(f"{BASE}/{project}/activity", headers=viewer)).status_code == 404
    await client.put(
        f"{BASE}/{project}/members", headers=owner, json={"email": "viewer@example.com", "permission": "view"}
    )
    assert (await _refresh(client, viewer, project)).status_code == 403
    assert (await client.get(f"{BASE}/{project}/activity", headers=viewer)).status_code == 200


async def test_refresh_is_limited_and_exclusive(app, client, staff, history):
    _, owner = staff
    project = await _create(client, owner)
    app.state.settings.activity_refreshes_per_minute = 1
    first, second = await asyncio.gather(_refresh(client, owner, project), _refresh(client, owner, project))
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    limited = await _refresh(client, owner, project)
    assert limited.status_code == 429 and limited.headers["Retry-After"]


async def test_failure_keeps_figures_and_a_new_address_discards_them(app, client, staff, admin, history, remotes):
    _, owner = staff
    project = await _create(client, owner)
    await _refresh(client, owner, project)
    history.rename(history.with_name("hidden"))
    failed = (await _refresh(client, owner, project)).json()
    assert failed["error"] and failed["commits_total"] == 5

    await client.patch(f"{BASE}/{project}", headers=owner, json={"github_url": "https://github.com/acme/other"})
    changed = (await client.get(f"{BASE}/{project}/activity", headers=admin)).json()
    assert changed["commits_total"] is None and changed["contributors"] == [] and changed["error"] is None
    broken = (await _refresh(client, owner, project)).json()
    assert broken["error"] and broken["commits_total"] is None
    async with app.state.db.session() as session:
        assert (await session.scalars(select(ProjectCommitDay))).all() == []


async def test_overview(app, client, staff, admin, history, remotes):
    _, owner = staff
    await make_user(app, "quiet@example.com")
    stale_url, unread_url = "https://github.com/acme/stale", "https://github.com/acme/unread"
    _commit(remotes.create(stale_url), "ancient", days_ago=60, email="outside@users.noreply.github.com")
    for name, url in [("Active", REPO), ("Copy", REPO), ("Stale", stale_url)]:
        await _refresh(client, owner, await _create(client, owner, name, url))
    await _create(client, owner, "Unread", unread_url)

    body = (await client.get(OVERVIEW, headers=admin)).json()
    assert [p["name"] for p in body["projects"]][0] == "Stale"
    assert body["projects"][-1]["name"] == "Unread" and body["projects"][-1]["inactive"] is False
    people = {p["email"]: p for p in body["people"]}
    assert (people["staff@example.com"]["commits_total"], people["staff@example.com"]["repositories"]) == (4, 1)
    outsider = people["outside@users.noreply.github.com"]
    assert (outsider["commits_total"], outsider["repositories"], outsider["commits_30d"]) == (2, 2, 1)
    assert people["quiet@example.com"]["commits_total"] == 0 and "admin@example.com" not in people

    inactive = await client.get(OVERVIEW, headers=admin, params={"inactive_only": True})
    assert [p["name"] for p in inactive.json()["projects"]] == ["Stale"]
    lenient = await client.get(OVERVIEW, headers=admin, params={"inactive_only": True, "inactive_days": 90})
    assert lenient.json()["projects"] == []


async def test_scheduler_reads_each_repository_once_when_due(app, client, staff, history, remotes):
    _, owner = staff
    first = await _create(client, owner, "One")
    await _create(client, owner, "Two")
    await _create(client, owner, "Missing", "https://github.com/acme/missing")
    task = app.state.activity_refresh

    await task.run_once()
    assert sorted(remotes.reads) == ["https://github.com/acme/missing", REPO]
    assert (await client.get(f"{BASE}/{first}/activity", headers=owner)).json()["commits_total"] == 5
    remotes.reads.clear()
    await task.run_once()
    assert remotes.reads == []

    async with app.state.db.session() as session:
        await session.execute(update(ProjectActivity).values(attempted_at=utcnow() - timedelta(hours=7)))
        await session.commit()
    await task.run_once()
    assert len(remotes.reads) == 2


def _publish(repo, content: str, name: str = "ReadMe.md") -> None:
    (repo / name).write_text(content)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "readme")


async def test_readme_follows_the_repository_until_edited(app, client, staff, remotes):
    _, owner = staff
    repo = remotes.create()
    _publish(repo, "# One")
    project = await _create(client, owner)
    files = f"{BASE}/{project}/readmes"

    async def current() -> dict:
        (summary,) = (await client.get(files, headers=owner)).json()
        return (await client.get(f"{files}/{summary['id']}", headers=owner)).json()

    await app.state.activity_refresh.run_once()
    first = await current()
    assert (first["filename"], first["source"], first["content"]) == ("README.md", "github", "# One")

    await _refresh(client, owner, project)
    assert (await current())["version"] == first["version"]
    _publish(repo, "# Two")
    await _refresh(client, owner, project)
    second = await current()
    assert second["content"] == "# Two"

    edit = {"content": "# Mine", "version": second["version"]}
    assert (await client.put(f"{files}/{second['id']}", headers=owner, json=edit)).status_code == 200
    _publish(repo, "# Three")
    await _refresh(client, owner, project)
    kept = await current()
    assert (kept["source"], kept["content"]) == ("manual", "# Mine")


@pytest.mark.parametrize("content", ["", "x" * 2048])
async def test_unusable_repository_readme_is_ignored(app, client, staff, remotes, content):
    _, owner = staff
    app.state.settings.readme_max_kb = 1
    _publish(remotes.create(), content)
    project = await _create(client, owner)
    refreshed = (await _refresh(client, owner, project)).json()
    assert refreshed["error"] is None and refreshed["commits_total"] == 1
    assert (await client.get(f"{BASE}/{project}/readmes", headers=owner)).json() == []


async def test_scheduler_can_be_disabled(app):
    assert app.state.activity_refresh._worker is None


async def test_activity_pages(app, client, staff, history):
    _, owner = staff
    project = await _create(client, owner)
    await make_user(app, "boss@example.com", "admin")
    page = f"/portal/projects/{project}"

    async def sign_in(email: str) -> dict[str, str]:
        client.cookies.clear()
        await client.post("/portal/login", data={"email": email, "password": "Passw0rd-long!"})
        return {"X-CSRF-Token": client.cookies["csrf_token"], "HX-Request": "true"}

    headers = await sign_in("staff@example.com")
    assert "has not been read yet" in (await client.get(page)).text
    refreshed = await client.post(f"{page}/activity/refresh", headers=headers)
    assert refreshed.headers["HX-Redirect"] == page
    shown = (await client.get(page)).text
    assert "Last 30 days" in shown and "outside@" not in shown
    assert 'href="/portal/activity"' not in (await client.get(page)).text
    assert (await client.get("/portal/activity")).status_code == 403
    assert (await client.get("/portal/activity/results")).status_code == 403

    await sign_in("boss@example.com")
    assert "outside@" in (await client.get(page)).text
    assert "Staff activity" in (await client.get("/portal/activity")).text
    results = (await client.get("/portal/activity/results", params={"inactive_days": 5})).text
    assert "Voice bot" in results and "outside@" in results
