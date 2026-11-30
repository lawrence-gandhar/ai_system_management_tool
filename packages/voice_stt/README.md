# voice-stt

Speech-to-text plug-in.

| Route | Description |
| --- | --- |
| `POST /api/v1/stt` | Multipart `file` plus optional `model`, `language` (ISO code), `task` (`transcribe`/`translate`) → `{model, text, language, duration_s, segments}`; usage counted in audio seconds |

Backends: `mlx_whisper` (Apple GPU), `openai_whisper` (model sizes such as `large-v3-turbo`) and `hf_transformers` (`automatic-speech-recognition` pipeline).

## Upload handling

Allowed types: wav, mp3, m4a, flac, ogg, opus, webm, mp4, aac. The client filename is only recorded in the request log (never used as a path), the body is streamed to a temporary directory with a size cap, and `ffprobe` must confirm real audio and its duration before the model runs. Requires `ffmpeg` and `ffprobe`.

## Config (env)

`MODELS_DIR`, `STT_MAX_UPLOAD_MB` (50), `STT_MAX_AUDIO_SECONDS` (3600), `STT_FFPROBE_BIN`.

## Standalone

```bash
voice-stt speech.wav --model mlx-community/whisper-tiny --backend mlx_whisper [--language en] [--json]
```

```bash
pytest packages/voice_stt
```
