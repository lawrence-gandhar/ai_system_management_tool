import re
from urllib.parse import urlparse

SERVICES = ("llm", "tts", "stt", "embed")

SERVICE_UNITS = {
    "llm": ("tokens", "requests"),
    "tts": ("characters", "requests"),
    "stt": ("audio_seconds", "requests"),
    "embed": ("tokens", "requests"),
}

PROVIDER_BACKENDS = {
    "llm": {"ollama": {"ollama"}},
    "embed": {"ollama": {"ollama"}},
    "tts": {"huggingface": {"mlx_audio", "hf_transformers"}},
    "stt": {"huggingface": {"mlx_whisper", "hf_transformers"}, "openai_whisper": {"openai_whisper"}},
}

_REF_PATTERNS = {
    "ollama": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$"),
    "huggingface": re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}$"),
    "openai_whisper": re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$"),
}


def validate_ref(provider: str, ref: str) -> None:
    pattern = _REF_PATTERNS.get(provider)
    if pattern is None or not pattern.fullmatch(ref):
        raise ValueError(f"invalid {provider} model reference")


def validate_model(task: str, provider: str, backend: str, ref: str) -> None:
    backends = PROVIDER_BACKENDS.get(task, {}).get(provider)
    if backends is None:
        raise ValueError(f"provider '{provider}' is not supported for task '{task}'")
    if backend not in backends:
        raise ValueError(f"backend '{backend}' is not supported for provider '{provider}'")
    validate_ref(provider, ref)


_HF_HOSTS = {"huggingface.co", "www.huggingface.co", "hf.co"}
_OLLAMA_HOSTS = {"ollama.com", "www.ollama.com"}
_OLLAMA_SKIP = {"library", "search", "blog", "download", "models"}


def normalize_ref(ref: str) -> str:
    return ref if ":" in ref.rsplit("/", 1)[-1] else f"{ref}:latest"


def _parse_repository_url(url: str) -> tuple[str, str] | None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("repository URL must start with https://")
    parts = [p for p in parsed.path.split("/") if p]
    if parsed.hostname in _HF_HOSTS:
        if len(parts) < 2:
            raise ValueError("Hugging Face URL must look like https://huggingface.co/<org>/<repo>")
        return "huggingface", "/".join(parts[:2])
    if parsed.hostname in _OLLAMA_HOSTS:
        if parts[:1] == ["library"]:
            parts = parts[1:]
        if not parts or parts[0] in _OLLAMA_SKIP or len(parts) > 2:
            raise ValueError("Ollama URL must look like https://ollama.com/library/<model>[:<tag>]")
        return "ollama", "/".join(parts)
    return None


def repository_url_for(provider: str, ref: str) -> str | None:
    if provider == "huggingface":
        return f"https://huggingface.co/{ref}"
    if provider == "ollama":
        return f"https://ollama.com/{ref if '/' in ref else f'library/{ref}'}"
    return None


def resolve_reference(provider: str, source_ref: str | None, repository_url: str | None) -> tuple[str, str | None]:
    if repository_url:
        parsed = _parse_repository_url(repository_url)
        if parsed:
            if parsed[0] != provider:
                raise ValueError(f"repository URL belongs to '{parsed[0]}', not '{provider}'")
            if source_ref and normalize_ref(source_ref) != normalize_ref(parsed[1]) and source_ref != parsed[1]:
                raise ValueError("repository URL does not match the model reference")
            source_ref = source_ref or parsed[1]
    if not source_ref:
        raise ValueError("a model reference or a repository URL is required")
    validate_ref(provider, source_ref)
    return source_ref, repository_url or repository_url_for(provider, source_ref)
