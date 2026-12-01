import logging
from collections.abc import Sequence
from datetime import datetime

import httpx
from voice_plugin_sdk import (
    DiscoveredModel,
    LoadedModelInfo,
    ModelRuntime,
    ModelSpec,
    ProgressCallback,
    RemoteLookupError,
    RuntimeProbe,
    normalize_ref,
)

from voice_ollama.core.cli import OllamaCLI, parse_size
from voice_ollama.core.client import OllamaClient, OllamaError
from voice_ollama.core.settings import OllamaSettings

log = logging.getLogger(__name__)

FOREVER_YEAR = 2100
MANIFEST_TYPE = "application/vnd.docker.distribution.manifest.v2+json"


class OllamaRuntime(ModelRuntime):
    discovery_provider = "ollama"
    serves_embeddings = False

    def __init__(self, cli: OllamaCLI, client: OllamaClient | None = None, settings: OllamaSettings | None = None):
        self._cli = cli
        self._client = client
        self._settings = settings or OllamaSettings()
        self._embedding_only: dict[tuple[str, str], bool] = {}

    def canonical_ref(self, ref: str) -> str:
        return normalize_ref(ref)

    async def discover(self) -> list[DiscoveredModel]:
        """Installed models this runtime can serve: embedding-only models, or all the others."""
        rows = await self._cli.installed()
        sizes = await self._sizes(rows)
        ids = {row["name"]: row.get("id", "") for row in rows if "name" in row}
        return [
            DiscoveredModel(name, name, "ollama", sizes[name])
            for name in sorted(sizes)
            if await self._is_embedding_only(name, ids.get(name, "")) == self.serves_embeddings
        ]

    async def _is_embedding_only(self, name: str, digest: str) -> bool:
        if self._client is None:
            return False
        if (known := self._embedding_only.get((name, digest))) is None:
            capabilities = await self._client.capabilities(name)
            known = "embedding" in capabilities and "completion" not in capabilities
            self._embedding_only[name, digest] = known
        return known

    async def local_sizes(self, specs: Sequence[ModelSpec]) -> dict[int, int]:
        sizes = await self._sizes()
        return {
            s.id: sizes[self.canonical_ref(s.source_ref)] for s in specs if self.canonical_ref(s.source_ref) in sizes
        }

    async def remote_size(self, provider: str, ref: str) -> int | None:
        if provider != "ollama":
            return None
        ref = self.canonical_ref(ref)
        name, tag = ref.rsplit(":", 1)
        namespace, _, model = name.rpartition("/")
        url = f"{self._settings.registry_url}/v2/{namespace or 'library'}/{model}/manifests/{tag}"
        try:
            async with httpx.AsyncClient(timeout=10) as http:
                response = await http.get(url, headers={"Accept": MANIFEST_TYPE})
            if response.status_code == 404:
                raise RemoteLookupError(f"'{ref}' was not found in the Ollama library")
            response.raise_for_status()
            manifest = response.json()
            return int(manifest.get("config", {}).get("size", 0)) + sum(int(x["size"]) for x in manifest["layers"])
        except RemoteLookupError:
            raise
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise RemoteLookupError(f"could not read '{ref}' from the Ollama library") from exc

    def path_for(self, spec: ModelSpec) -> None:
        return None

    async def installed(self, spec: ModelSpec) -> bool:
        return self.canonical_ref(spec.source_ref) in await self._names(self._cli.installed)

    async def download(self, spec: ModelSpec, on_progress: ProgressCallback) -> None:
        await self._cli.pull(spec.source_ref, on_progress)

    async def remove(self, spec: ModelSpec) -> None:
        await self._cli.remove(spec.source_ref)

    async def load(self, spec: ModelSpec) -> None:
        await self._cli.start(spec.source_ref)

    async def unload(self, spec: ModelSpec) -> None:
        await self._cli.stop(spec.source_ref)

    async def probe(self) -> RuntimeProbe | None:
        if self._client is None:
            return None
        try:
            version, running, latency = await self._client.probe()
        except OllamaError as exc:
            return RuntimeProbe(online=False, error=str(exc))
        return RuntimeProbe(
            online=True,
            latency_ms=round(latency, 1),
            version=version,
            loaded=tuple(_loaded_info(row) for row in running if "name" in row),
        )

    async def loaded_ids(self, specs: Sequence[ModelSpec]) -> set[int]:
        running = await self._names(self._cli.running)
        return {s.id for s in specs if self.canonical_ref(s.source_ref) in running}

    async def _sizes(self, installed: list[dict[str, str]] | None = None) -> dict[str, int]:
        if installed is None:
            installed = await self._cli.installed()
        rows = {row["name"]: parse_size(row.get("size")) for row in installed if "name" in row}
        if self._client is not None:
            try:
                rows.update({n: b for n, b in (await self._client.tags()).items() if n in rows})
            except Exception:
                log.debug("exact model sizes unavailable; using CLI sizes", exc_info=True)
        return rows

    @staticmethod
    async def _names(fetch) -> set[str]:
        return {row["name"] for row in await fetch() if "name" in row}


class OllamaEmbeddingRuntime(OllamaRuntime):
    """Embedding models cannot be run from the CLI, so they are loaded by embedding a short text."""

    serves_embeddings = True

    async def load(self, spec: ModelSpec) -> None:
        await self._client.embed(
            {"model": spec.source_ref, "input": "warm up", "keep_alive": self._settings.keep_alive}
        )

    async def probe(self) -> RuntimeProbe | None:
        return None  # the chat runtime already monitors the shared Ollama server


def _loaded_info(row: dict) -> LoadedModelInfo:
    expires = row.get("expires_at")
    parsed = datetime.fromisoformat(expires) if expires else None
    return LoadedModelInfo(
        name=row["name"],
        size_bytes=int(row.get("size", 0)),
        vram_bytes=int(row.get("size_vram", 0)),
        context_length=row.get("context_length"),
        expires_at=parsed,
        keep_forever=parsed is not None and parsed.year >= FOREVER_YEAR,
    )
