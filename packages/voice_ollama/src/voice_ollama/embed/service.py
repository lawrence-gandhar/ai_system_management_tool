from voice_plugin_sdk import ModelSpec, Usage

from voice_ollama.core.client import OllamaClient
from voice_ollama.core.settings import OllamaSettings
from voice_ollama.embed.schemas import EmbeddingRequest


class EmbeddingService:
    def __init__(self, client: OllamaClient, settings: OllamaSettings):
        self._client = client
        self._settings = settings

    async def embed(self, spec: ModelSpec, request: EmbeddingRequest, usage: Usage) -> list[list[float]]:
        """One vector per input text. Inputs longer than the model's context are truncated by Ollama."""
        usage.input_text = "\n\n".join(request.texts)
        payload = {"model": spec.source_ref, "input": request.texts, "keep_alive": self._settings.keep_alive}
        if request.dimensions is not None:
            payload["dimensions"] = request.dimensions
        record = await self._client.embed(payload)
        usage.prompt_tokens = record.get("prompt_eval_count", 0)
        return record["embeddings"]
