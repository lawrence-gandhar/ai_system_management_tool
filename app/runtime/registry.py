from collections.abc import Mapping

from voice_plugin_sdk import ApiError, ModelRuntime, ModelSpec

from app.db.models import AIModel


class Runtimes:
    def __init__(self, by_task: Mapping[str, ModelRuntime]):
        self._by_task = dict(by_task)

    def for_task(self, task: str) -> ModelRuntime:
        runtime = self._by_task.get(task)
        if runtime is None:
            raise ApiError(409, "service_unavailable", f"no '{task}' plug-in is installed")
        return runtime

    def available_tasks(self) -> set[str]:
        return set(self._by_task)

    def sharing_provider(self, task: str) -> list[str]:
        """``task`` and every other task whose models come from the same discovering provider."""
        provider = self.for_task(task).discovery_provider
        if provider is None:
            return [task]
        return sorted(t for t, runtime in self._by_task.items() if runtime.discovery_provider == provider)


def to_spec(model: AIModel) -> ModelSpec:
    return ModelSpec(
        id=model.id,
        name=model.name,
        task=model.task,
        provider=model.provider,
        backend=model.backend,
        source_ref=model.source_ref,
        local_path=model.local_path,
        config=model.config or {},
        created=int(model.created_at.timestamp()) if model.created_at else 0,
    )
