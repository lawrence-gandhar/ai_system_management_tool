import asyncio


async def probe_duration(path: str, ffprobe_bin: str) -> float:
    try:
        proc = await asyncio.create_subprocess_exec(
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
        return float(out.decode().strip())
    except (FileNotFoundError, TimeoutError, ValueError) as exc:
        raise ValueError("file is not valid audio") from exc
