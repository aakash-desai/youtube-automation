"""Narration via Azure Speech neural voices.

Piper is free and runs locally, but it sounds like a free local model, and
that is one of the two things that make an automated channel obvious. Azure
neural voices cost about $15 per million characters -- roughly 8 US cents
for a five-minute video.

The REST endpoint is used rather than the Speech SDK: the SDK is a large
binary dependency, and all that is needed here is one POST returning a wav.
"""

import wave
from pathlib import Path
from xml.sax.saxutils import escape

import requests

# A RIFF wav, so duration probing, the silence padding and the concat
# demuxer all work against it unchanged -- exactly as they do for Piper.
# 24kHz mono matches what the rest of the pipeline already handles.
FORMAT = "riff-24khz-16bit-mono-pcm"


def _url(region):
    return f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"


def synth(key, region, voice, text, out_path, rate="0%", timeout=120):
    """Render text to a wav file and return its duration in seconds.

    Same contract as voice.synth, so main.py can swap one for the other.
    """
    # The narration is model output and will contain apostrophes and the
    # occasional ampersand. Unescaped, those make the SSML invalid and the
    # service answers 400.
    # The voice name starts with its locale (hi-IN-MadhurNeural).
    lang = voice[:5] if voice[2:3] == "-" else "en-US"
    ssml = (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        f'xml:lang="{escape(lang)}">'
        f'<voice name="{escape(voice)}">'
        f'<prosody rate="{escape(rate)}">{escape(text)}</prosody>'
        "</voice></speak>"
    )

    response = requests.post(
        _url(region),
        headers={
            "Ocp-Apim-Subscription-Key": key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": FORMAT,
            "User-Agent": "yt-autopilot",
        },
        data=ssml.encode("utf-8"),
        timeout=timeout,
    )
    if not response.ok:
        # 401 is a wrong key, 403 usually a key from a different region.
        raise RuntimeError(
            f"azure speech {response.status_code}: {response.text[:200]}"
        )

    Path(out_path).write_bytes(response.content)
    with wave.open(str(out_path)) as w:
        return w.getnframes() / w.getframerate()
