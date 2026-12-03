"""Narration via Piper (local, CPU, no API)."""

import subprocess
import wave
from pathlib import Path

import requests

REPO = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

# Piper voice files live at <lang>/<locale>/<speaker>/<quality>/<name>.onnx
# e.g. en_US-amy-medium -> en/en_US/amy/medium/en_US-amy-medium.onnx


def ensure_voice(name, dest_dir):
    """Download the voice model and its config if not already present."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    onnx = dest / f"{name}.onnx"

    locale, speaker, quality = name.split("-")
    path = f"{locale.split('_')[0]}/{locale}/{speaker}/{quality}/{name}.onnx"

    for suffix in ("", ".json"):
        target = Path(str(onnx) + suffix)
        if target.exists():
            continue
        r = requests.get(f"{REPO}/{path}{suffix}", timeout=300)
        r.raise_for_status()
        target.write_bytes(r.content)

    return onnx


def silence(like_wav, out_path, seconds):
    """Write a silent wav byte-identical in format to an existing one.

    Intro and outro cards need matching audio or the tracks desync. The
    concat demuxer stream-copies, so a sample rate or channel count that
    differs from Piper's output would corrupt the whole narration rather
    than just the silent part. Copying the params guarantees a match.
    """
    with wave.open(str(like_wav)) as src:
        params = src.getparams()

    frames = max(0, int(seconds * params.framerate))
    with wave.open(str(out_path), "wb") as dst:
        dst.setparams(params)
        dst.writeframes(b"\x00" * (frames * params.sampwidth * params.nchannels))
    return out_path


def synth(model, text, out_path, length_scale=1.0):
    """Render text to a wav file and return its duration in seconds."""
    subprocess.run(
        [
            "piper",
            "--model", str(model),
            "--length-scale", str(length_scale),
            "--output_file", str(out_path),
        ],
        input=text.encode("utf-8"),
        check=True,
        capture_output=True,
    )

    with wave.open(str(out_path)) as w:
        return w.getnframes() / w.getframerate()
