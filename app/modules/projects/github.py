"""Public GitHub repositories: URL validation and README retrieval."""

import asyncio
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from voice_plugin_sdk import ApiError

WEB_HOST = "github.com"
API_HOST = "api.github.com"
MAX_REDIRECTS = 3
HEADERS = {
    "Accept": "application/vnd.github.raw+json",
    "User-Agent": "readme-importer",
    "X-GitHub-Api-Version": "2022-11-28",
}
_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_REPOSITORY = re.compile(r"[A-Za-z0-9._-]{1,100}")


@dataclass(frozen=True)
class Repository:
    owner: str
    name: str

    @property
    def url(self) -> str:
        return f"https://{WEB_HOST}/{self.owner}/{self.name}"

    @property
    def readme_api_url(self) -> str:
        return f"https://{API_HOST}/repos/{self.owner}/{self.name}/readme"


def parse_repo_url(value: str) -> Repository:
    invalid = ValueError(f"use a repository address like https://{WEB_HOST}/owner/repository")
    value = value.strip()
    if any(c.isspace() or not c.isprintable() for c in value) or "?" in value or "#" in value:
        raise invalid
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise invalid from exc
    if parts.scheme != "https" or parts.netloc.lower() != WEB_HOST:
        raise invalid
    path = parts.path.removeprefix("/").removesuffix("/").split("/")
    if len(path) != 2:
        raise invalid
    owner, name = path[0], path[1].removesuffix(".git")
    if not _OWNER.fullmatch(owner) or not _REPOSITORY.fullmatch(name) or name in (".", ".."):
        raise invalid
    return Repository(owner, name)


def _failure(response: httpx.Response) -> ApiError:
    if response.status_code == 404:
        return ApiError(404, "github_readme_not_found", "no README found; the repository must exist and be public")
    limited = response.status_code == 429 or (
        response.status_code == 403
        and (response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers)
    )
    if limited:
        return ApiError(429, "github_rate_limited", "GitHub rate limit reached; try again later")
    return ApiError(502, "github_unavailable", f"GitHub returned status {response.status_code}")


async def _read_limited(response: httpx.Response, max_bytes: int) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise ApiError(413, "readme_too_large", f"README exceeds {max_bytes // 1024} KB")
    return bytes(body)


async def _download(client: httpx.AsyncClient, url: str, max_bytes: int) -> bytes:
    # Redirects (renamed repositories) are followed by hand so they can never leave the GitHub API.
    for _ in range(MAX_REDIRECTS + 1):
        async with client.stream("GET", url) as response:
            if response.next_request is not None:
                target = response.next_request.url
                if target.scheme != "https" or target.host != API_HOST:
                    break
                url = str(target)
                continue
            if response.status_code != 200:
                raise _failure(response)
            return await _read_limited(response, max_bytes)
    raise ApiError(502, "github_unavailable", "GitHub redirected the request unexpectedly")


async def fetch_readme(repository: Repository, *, timeout_s: float, max_bytes: int) -> bytes:
    try:
        async with asyncio.timeout(timeout_s), httpx.AsyncClient(headers=HEADERS, timeout=timeout_s) as client:
            return await _download(client, repository.readme_api_url, max_bytes)
    except (httpx.HTTPError, TimeoutError) as exc:
        raise ApiError(502, "github_unavailable", "could not reach GitHub") from exc
