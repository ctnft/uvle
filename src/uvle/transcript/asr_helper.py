"""Stand-alone helper run by an external interpreter that has openai-whisper installed. UVLE never imports it.

Loads a model from a local file (no download is possible: a path, not a model name, is given), transcribes one
16 kHz mono WAV and writes timestamped segments as JSON. The result is machine output, never a verification.
"""
import argparse
import json
import sys
import wave


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--audio", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--language", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    import numpy as np
    import torch
    import whisper
    with wave.open(a.audio, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            print("expected 16 kHz mono 16-bit audio", file=sys.stderr)
            return 2
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    model = whisper.load_model(a.model, device="cpu")
    res = whisper.transcribe(model, audio, language=a.language, fp16=False, verbose=None, temperature=0.0,
                             condition_on_previous_text=False)
    out = {"whisper": whisper.__version__, "torch": torch.__version__,
           "segments": [{"start_ms": int(s["start"] * 1000), "end_ms": int(s["end"] * 1000), "text": s["text"].strip(),
                         "avg_logprob": round(float(s["avg_logprob"]), 3),
                         "no_speech_prob": round(float(s["no_speech_prob"]), 3)} for s in res["segments"]]}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
