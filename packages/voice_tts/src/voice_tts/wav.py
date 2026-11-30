import io

import numpy as np
import soundfile as sf


def encode_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    buffer = io.BytesIO()
    sf.write(buffer, np.asarray(samples, dtype=np.float32).reshape(-1), sample_rate, format="WAV", subtype="PCM_16")
    return buffer.getvalue()
