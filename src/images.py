"""Scene imagery generated with Azure OpenAI.

Openverse returns what a Creative Commons photo library contains, which for
a gaming or anime topic is "person holding controller" and "headphones on
table". No amount of prompt tuning fixes that -- the pictures simply are
not in the library. Generating them costs about four US cents each.

Uses the Azure v1 API surface, where the plain OpenAI client points at the
resource and no dated api-version has to be tracked.
"""

import base64
import time
from pathlib import Path

import requests
from openai import OpenAI

# gpt-image sizes. The square is never used: a 1024x1024 image cropped to
# 16:9 throws away a third of the frame the model composed.
SIZES = {"landscape": "1536x1024", "portrait": "1024x1536"}

# Image quota on a Visual Studio subscription starts at 2 requests per
# minute, so a dozen scenes cannot be generated back to back. Pacing the
# calls is better than letting them 429: a refused request still costs
# wall-clock time, and once the retries run out the scene silently drops
# to a stock photo and the video's look breaks.
_last_call = 0.0

# Backstop for when the pacing is not enough -- another job sharing the
# deployment, or a quota lower than configured.
RETRY_WAITS = (0, 20, 45)


def _pace(min_interval):
    global _last_call
    wait = min_interval - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.monotonic()


def _is_rate_limit(exc):
    return "429" in str(exc) or type(exc).__name__ == "RateLimitError"


def client(endpoint, key):
    base = endpoint.rstrip("/")
    if not base.endswith("/openai/v1"):
        base = f"{base}/openai/v1"
    return OpenAI(base_url=f"{base}/", api_key=key)


def generate(api, deployment, query, out_path, orientation="landscape",
             quality="medium", style="", timeout=180, rpm=2):
    """Generate one scene image. Returns a provenance dict.

    The style prefix matters more than it looks: without it twelve
    independently generated images have twelve different looks and the
    video reads as a collage rather than one piece.
    """
    prompt = f"{style.strip()}. {query}".strip(". ") if style else query
    interval = 60.0 / rpm if rpm else 0.0

    result = None
    for attempt, wait in enumerate(RETRY_WAITS):
        if wait:
            time.sleep(wait)
        _pace(interval)
        try:
            result = api.with_options(timeout=timeout).images.generate(
                model=deployment,
                prompt=prompt,
                size=SIZES.get(orientation, SIZES["landscape"]),
                quality=quality,
                n=1,
            )
            break
        except Exception as exc:
            # A content-filter refusal will never succeed on a retry; only
            # throttling is worth waiting out.
            if not _is_rate_limit(exc) or attempt == len(RETRY_WAITS) - 1:
                raise
            print(f"[images] throttled, waiting {RETRY_WAITS[attempt + 1]}s")

    item = result.data[0]
    if getattr(item, "b64_json", None):
        data = base64.b64decode(item.b64_json)
    elif getattr(item, "url", None):
        data = requests.get(item.url, timeout=timeout).content
    else:
        raise LookupError(f"no image returned for {query!r}")

    Path(out_path).write_bytes(data)
    return {
        "id": f"generated:{query}",
        # Nothing to attribute: no third party holds rights in this image.
        # Kept as an empty string so _credits_block skips it.
        "credit": "",
        "licence": "generated",
        "source": "",
        "query": prompt,
        "generated": True,
    }
