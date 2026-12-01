from enum import StrEnum


class Section(StrEnum):
    AUTH = "auth"
    USERS = "users"
    API_KEYS = "api_keys"
    MODELS = "models"
    USAGE = "usage"
    AUDIT = "audit"
    PLUGINS = "plugins"
    SYSTEM = "system"
    LOGS = "logs"
    OLLAMA = "ollama"
    LLM = "llm"
    TTS = "tts"
    STT = "stt"
    EMBED = "embed"
    PROJECTS = "projects"
    PORTAL = "portal"
    CORE = "core"


class Kind(StrEnum):
    AUDIT = "audit"
    APP = "app"
    ACCESS = "access"


class Level(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


_MODULES = {
    **{f"app.modules.{s.value}": s for s in Section},
    "app.plugins": Section.PLUGINS,
    "app.logstore": Section.LOGS,
    "app.runtime.log_maintenance": Section.LOGS,
    "app.runtime.activity_refresh": Section.PROJECTS,
    "app.runtime.monitor": Section.OLLAMA,
    "app.runtime.jobs": Section.MODELS,
    "app.runtime.sync": Section.MODELS,
    "app.runtime.registry": Section.MODELS,
    "voice_ollama": Section.OLLAMA,
    "voice_ollama.llm": Section.LLM,
    "voice_ollama.embed": Section.EMBED,
    "voice_ollama.health": Section.OLLAMA,
    "voice_tts": Section.TTS,
    "voice_stt": Section.STT,
    "portal_ui": Section.PORTAL,
}

_ACTION_PREFIXES = {
    "auth": Section.AUTH,
    "api_key": Section.API_KEYS,
    "user": Section.USERS,
    "model": Section.MODELS,
    "plugin": Section.PLUGINS,
    "ollama": Section.OLLAMA,
    "project": Section.PROJECTS,
}


def section_for_module(name: str) -> Section:
    """Resolve a module or logger name to a section by its longest mapped dotted prefix."""
    while name:
        if section := _MODULES.get(name):
            return section
        name = name.rpartition(".")[0]
    return Section.CORE


def section_for_action(action: str) -> Section:
    return _ACTION_PREFIXES.get(action.partition(".")[0], Section.CORE)
