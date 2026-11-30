import argparse
import asyncio
import json

from voice_plugin_sdk import ModelSpec, validate_model

from voice_stt.engine import STTEngine
from voice_stt.settings import STTSettings


async def _run(args: argparse.Namespace) -> None:
    provider = "openai_whisper" if args.backend == "openai_whisper" else "huggingface"
    validate_model("stt", provider, args.backend, args.model)
    engine = STTEngine(STTSettings())
    spec = ModelSpec(id=0, name=args.model, task="stt", provider=provider, backend=args.backend, source_ref=args.model)
    spec = spec.model_copy(update={"local_path": engine.path_for(spec)})
    if not await engine.installed(spec):
        await engine.download(spec, lambda pct: print(f"\rdownloading {pct:.0f}%", end="", flush=True))
    result = await engine.transcribe(spec, args.audio, args.language, args.task)
    print(json.dumps(result, indent=2) if args.json else result["text"])


def main() -> None:
    parser = argparse.ArgumentParser(prog="voice-stt", description="Transcribe an audio file")
    parser.add_argument("audio")
    parser.add_argument(
        "--model", required=True, help="Hugging Face repo id, or a whisper model name for openai_whisper"
    )
    parser.add_argument(
        "--backend", choices=["mlx_whisper", "openai_whisper", "hf_transformers"], default="mlx_whisper"
    )
    parser.add_argument("--language")
    parser.add_argument("--task", choices=["transcribe", "translate"], default="transcribe")
    parser.add_argument("--json", action="store_true")
    asyncio.run(_run(parser.parse_args()))
