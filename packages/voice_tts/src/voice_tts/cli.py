import argparse
import asyncio
from pathlib import Path

from voice_plugin_sdk import ModelSpec, validate_model

from voice_tts.engine import TTSEngine
from voice_tts.settings import TTSSettings


async def _run(args: argparse.Namespace) -> None:
    validate_model("tts", "huggingface", args.backend, args.model)
    engine = TTSEngine(TTSSettings())
    spec = ModelSpec(
        id=0, name=args.model, task="tts", provider="huggingface", backend=args.backend, source_ref=args.model
    )
    spec = spec.model_copy(update={"local_path": engine.path_for(spec)})
    if not await engine.installed(spec):
        await engine.download(spec, lambda pct: print(f"\rdownloading {pct:.0f}%", end="", flush=True))
    Path(args.output).write_bytes(await engine.synthesize(spec, args.text, args.voice, args.speed))


def main() -> None:
    parser = argparse.ArgumentParser(prog="voice-tts", description="Synthesize speech to a WAV file")
    parser.add_argument("text")
    parser.add_argument("--model", required=True, help="Hugging Face repo id")
    parser.add_argument("--backend", choices=["mlx_audio", "hf_transformers"], default="mlx_audio")
    parser.add_argument("--voice")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("-o", "--output", default="out.wav")
    asyncio.run(_run(parser.parse_args()))
