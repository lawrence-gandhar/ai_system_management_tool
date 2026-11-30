import asyncio
import os
import re
from collections.abc import Callable

from voice_plugin_sdk.catalog import validate_ref

from voice_ollama.core.settings import OllamaSettings

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_PULL_LINE = re.compile(r"pulling (\w+):\s+(\d{1,3})%")
_VERSION = re.compile(r"version is (\S+)")
_COLUMNS = re.compile(r"\s{2,}")
_SIZE = re.compile(r"^([\d.]+)\s*([KMGT]?B)$", re.IGNORECASE)
_UNITS = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4}


class OllamaCLIError(RuntimeError):
    pass


def parse_size(text: str | None) -> int:
    match = _SIZE.match((text or "").strip())
    return int(float(match.group(1)) * _UNITS[match.group(2).upper()]) if match else 0


def parse_table(text: str) -> list[dict[str, str]]:
    lines = [line for line in _ANSI.sub("", text).splitlines() if line.strip()]
    if len(lines) < 2:
        return []
    headers = [h.lower() for h in _COLUMNS.split(lines[0].strip())]
    return [dict(zip(headers, _COLUMNS.split(line.strip()), strict=False)) for line in lines[1:]]


class OllamaCLI:
    def __init__(self, settings: OllamaSettings):
        self._settings = settings

    async def _spawn(self, *args: str, merge_stderr: bool = False) -> asyncio.subprocess.Process:
        env = {**os.environ, "OLLAMA_HOST": self._settings.host}
        try:
            return await asyncio.create_subprocess_exec(
                self._settings.bin,
                *args,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise OllamaCLIError("ollama binary not found") from exc

    async def _run(self, *args: str) -> str:
        proc = await self._spawn(*args)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), self._settings.cmd_timeout_s)
        except TimeoutError as exc:
            proc.kill()
            raise OllamaCLIError(f"ollama {args[0]} timed out") from exc
        if proc.returncode:
            raise OllamaCLIError(_ANSI.sub("", err.decode(errors="replace")).strip() or f"ollama {args[0]} failed")
        return out.decode(errors="replace")

    async def version(self) -> str | None:
        proc = await self._spawn("--version", merge_stderr=True)
        out, _ = await asyncio.wait_for(proc.communicate(), self._settings.cmd_timeout_s)
        matches = _VERSION.findall(out.decode(errors="replace"))
        return matches[-1] if matches else None

    async def installed(self) -> list[dict[str, str]]:
        return parse_table(await self._run("list"))

    async def running(self) -> list[dict[str, str]]:
        return parse_table(await self._run("ps"))

    async def start(self, ref: str) -> None:
        validate_ref("ollama", ref)
        await self._run("run", ref, "--keepalive", self._settings.keep_alive, "")

    async def stop(self, ref: str) -> None:
        validate_ref("ollama", ref)
        await self._run("stop", ref)

    async def remove(self, ref: str) -> None:
        validate_ref("ollama", ref)
        await self._run("rm", ref)

    async def pull(self, ref: str, on_progress: Callable[[float], None]) -> None:
        validate_ref("ollama", ref)
        proc = await self._spawn("pull", ref, merge_stderr=True)
        layers: dict[str, int] = {}
        reported = 0.0
        last_line = ""
        try:
            async with asyncio.timeout(self._settings.pull_timeout_s):
                buffer = ""
                while chunk := await proc.stdout.read(4096):
                    *lines, buffer = re.split(r"[\r\n]", buffer + _ANSI.sub("", chunk.decode(errors="replace")))
                    for line in filter(str.strip, lines):
                        last_line = line.strip()
                        if match := _PULL_LINE.search(line):
                            layers[match[1]] = int(match[2])
                            reported = max(reported, min(99.0, sum(layers.values()) / len(layers)))
                            on_progress(reported)
                await proc.wait()
        except BaseException:
            proc.kill()
            raise
        if proc.returncode:
            raise OllamaCLIError(last_line or "ollama pull failed")
