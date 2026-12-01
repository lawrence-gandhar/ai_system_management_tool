"""Commit history and README of a public repository, read with git from a temporary history-only clone."""

import asyncio
import contextlib
import os
import signal
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime

from app.modules.projects.github import Repository

MAX_COMMITS = 200_000
ALLOWED_PROTOCOLS = "https"
# Only these reach git, so no user or system configuration, credential or prompt can influence it.
PASSED_ENVIRONMENT = (
    "PATH",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "GIT_SSL_CAINFO",
)
CONFIG = ("-c", "credential.helper=", "-c", "http.followRedirects=false", "-c", "log.mailmap=false")
_LINE_LIMIT = 1024 * 1024
README_NAMES = ("readme.md", "readme.markdown", "readme")  # in order of preference
_FILE_MODES = ("100644", "100755")  # excludes symbolic links


class HistoryError(Exception):
    """A failure with a message that is safe to show to users."""


@dataclass(frozen=True)
class CommitDay:
    email: str
    name: str
    day: date
    commits: int


@dataclass(frozen=True)
class History:
    days: Sequence[CommitDay]
    last_commit_at: datetime | None
    readme: bytes | None = None


def clone_source(repository: Repository) -> str:
    return f"{repository.url}.git"


def _environment(home: str) -> dict[str, str]:
    return {
        **{name: os.environ[name] for name in PASSED_ENVIRONMENT if name in os.environ},
        "HOME": home,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": ALLOWED_PROTOCOLS,
        "LC_ALL": "C",
    }


async def _spawn(git_bin: str, home: str, *args: str, stdout: int, stderr: int) -> asyncio.subprocess.Process:
    try:
        return await asyncio.create_subprocess_exec(
            git_bin,
            *CONFIG,
            *args,
            env=_environment(home),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            limit=_LINE_LIMIT,
            start_new_session=True,
        )
    except (FileNotFoundError, PermissionError) as exc:
        raise HistoryError("git is not available on the server") from exc


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)  # git runs helpers that must stop with it
        except ProcessLookupError, PermissionError:
            # The group has already exited; macOS reports that as a permission error.
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await process.communicate()  # drains unread output so the exit can be collected


def _clone_failure(stderr: str) -> HistoryError:
    text = stderr.lower()
    if "returned error: 30" in text or "redirect" in text:
        return HistoryError("the repository has moved; update the project's GitHub address")
    if any(s in text for s in ("not found", "could not read username", "authentication failed", "returned error: 40")):
        return HistoryError("repository not found; it must exist and be public")
    return HistoryError("git could not download the repository")


async def _clone(git_bin: str, home: str, source: str, target: str) -> None:
    process = await _spawn(
        git_bin,
        home,
        *("clone", "--quiet", "--bare", "--filter=tree:0", "--no-tags", "--", source, target),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await process.communicate()
    finally:
        await _stop(process)
    if process.returncode:
        raise _clone_failure(stderr.decode(errors="replace"))


async def _read_log(git_bin: str, home: str, target: str) -> History:
    process = await _spawn(
        git_bin,
        home,
        f"--git-dir={target}",
        *("log", "--branches", "--no-merges", "--no-show-signature", "--format=%ae%x00%an%x00%aI"),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    counts: dict[tuple[str, date], int] = {}
    names: dict[str, str] = {}
    latest: datetime | None = None
    total = 0
    try:
        while line := await process.stdout.readline():
            total += 1
            if total > MAX_COMMITS:
                raise HistoryError(f"the repository has more than {MAX_COMMITS:,} commits")
            try:
                email, name, stamp = line.decode(errors="replace").rstrip("\n").split("\x00")
                authored = datetime.fromisoformat(stamp).astimezone(UTC)
            except ValueError, OverflowError:
                continue  # commits with malformed author data are not counted
            email = email.strip().lower()[:320]
            names.setdefault(email, name[:200])  # the log is newest first, so this is the latest name
            key = (email, authored.date())
            counts[key] = counts.get(key, 0) + 1
            latest = authored if latest is None else max(latest, authored)
        if await process.wait():
            raise HistoryError("git could not read the commit history")
    except ValueError as exc:  # a line longer than the stream limit
        raise HistoryError("git could not read the commit history") from exc
    finally:
        await _stop(process)
    days = [CommitDay(email, names[email], day, commits) for (email, day), commits in counts.items()]
    return History(days, latest)


async def _capture(git_bin: str, home: str, limit: int, *args: str) -> bytes | None:
    """Output of a git command, or None if it fails or exceeds ``limit`` bytes."""
    process = await _spawn(git_bin, home, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    output = bytearray()
    try:
        while len(output) <= limit and (chunk := await process.stdout.read(65536)):
            output += chunk
        if len(output) > limit or await process.wait():
            return None
        return bytes(output)
    finally:
        await _stop(process)


async def _read_readme(git_bin: str, home: str, target: str, max_bytes: int) -> bytes | None:
    """The README in the root of the default branch; git downloads it on demand."""
    listing = await _capture(git_bin, home, _LINE_LIMIT, f"--git-dir={target}", "ls-tree", "-z", "HEAD")
    found: dict[str, str] = {}
    for entry in (listing or b"").decode(errors="replace").split("\x00"):
        details, _, name = entry.partition("\t")
        fields = details.split()
        if len(fields) == 3 and fields[0] in _FILE_MODES:
            found[name.lower()] = fields[2]
    blob = next((found[name] for name in README_NAMES if name in found), None)
    if blob is None:
        return None
    return await _capture(git_bin, home, max_bytes, f"--git-dir={target}", "cat-file", "blob", blob)


async def fetch_history(repository: Repository, *, git_bin: str, timeout_s: float, readme_max_bytes: int) -> History:
    with tempfile.TemporaryDirectory(prefix="project-history-", ignore_cleanup_errors=True) as workdir:
        target = os.path.join(workdir, "repository.git")
        try:
            async with asyncio.timeout(timeout_s):
                await _clone(git_bin, workdir, clone_source(repository), target)
                history = await _read_log(git_bin, workdir, target)
                return replace(history, readme=await _read_readme(git_bin, workdir, target, readme_max_bytes))
        except TimeoutError as exc:
            raise HistoryError("reading the repository took too long") from exc
