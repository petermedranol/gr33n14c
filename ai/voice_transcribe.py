"""Transcribe one WAV locally (CPU) and print {"text": "..."} as JSON.

Runs in its own venv (%LOCALAPPDATA%/greeniac-voz/venv, package faster-whisper) so its
dependencies never touch the detectors' venv. Called by voice.py.
"""

import json
import os
import pathlib
import sys
import wave

import numpy as np
from faster_whisper import WhisperModel

MODELS = pathlib.Path(os.getenv("LOCALAPPDATA", "")) / "greeniac-voz" / "modelos"
# Whisper invents these on barks and noise.
INVENTED = ("suscríbete", "suscribete", "subtítulos", "subtitulos", "gracias por ver", "amara.org")


def reliable(seg) -> bool:
    text = seg.text.strip().lower()
    return (bool(text) and seg.no_speech_prob < 0.6 and seg.avg_logprob > -0.9
            and not any(phrase in text for phrase in INVENTED))


def load(path: str) -> np.ndarray:
    """voice.py's 32 kHz mono WAV as the 16 kHz float audio Whisper expects.

    Read by hand: faster-whisper's own decoder breaks with recent PyAV versions.
    """
    with wave.open(path, "rb") as fh:
        x = np.frombuffer(fh.readframes(fh.getnframes()), np.int16).astype(np.float32) / 32768.0
    x = x[:len(x) // 2 * 2].reshape(-1, 2).mean(1)
    return x * min(30.0, 0.5 / (np.abs(x).max() + 1e-6))  # distant voices come in very faint


def main() -> None:
    model = WhisperModel(os.getenv("VOICE_MODEL", "small"), device="cpu", compute_type="int8",
                         cpu_threads=6, download_root=str(MODELS))
    audio, text = load(sys.argv[1]), ""
    for vad in (True, False):  # the voice filter discards shouts mixed with barks
        segments, _ = model.transcribe(audio, language="es", beam_size=3, vad_filter=vad,
                                       condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segments if reliable(s))
        if text:
            break
    sys.stdout.buffer.write(json.dumps({"text": text}, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
