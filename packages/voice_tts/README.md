# voice-tts

Text-to-speech plug-in.

| Route | Description |
| --- | --- |
| `POST /api/v1/tts` | `{text, model?, voice?, speed?}` → `audio/wav`; usage counted in characters |
| `GET /api/v1/tts/voices?model=` | Voices the model offers |

Backends: `mlx_audio` (Apple GPU; Kokoro and other mlx-audio models) and `hf_transformers` (`text-to-speech` pipeline; ignores `voice` and `speed`). Models load on first use or from the admin load action.

Install extras: `pip install -e "packages/voice_tts[mlx,hf]"`. Kokoro also needs the spaCy model `en_core_web_sm` (pinned in `requirements.txt`); out-of-dictionary words use the espeak library bundled in `espeakng-loader`, so no system install is needed.

## Config (env)

`MODELS_DIR`, `TTS_MAX_CHARS` (default 5000).

## Standalone

```bash
voice-tts "Hello there" --model mlx-community/Kokoro-82M-bf16 --backend mlx_audio -o hello.wav
```

Downloads the model into `MODELS_DIR` when missing.

```bash
pytest packages/voice_tts
```
