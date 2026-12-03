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
