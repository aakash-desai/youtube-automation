"""Scene imagery generated with Azure OpenAI.

Openverse returns what a Creative Commons photo library contains, which for
a gaming or anime topic is "person holding controller" and "headphones on
table". No amount of prompt tuning fixes that -- the pictures simply are
not in the library. Generating them costs about four US cents each.

Uses the Azure v1 API surface, where the plain OpenAI client points at the
resource and no dated api-version has to be tracked.
"""

import base64
from pathlib import Path

import requests
from openai import OpenAI

# gpt-image sizes. The square is never used: a 1024x1024 image cropped to
# 16:9 throws away a third of the frame the model composed.
SIZES = {"landscape": "1536x1024", "portrait": "1024x1536"}


def client(endpoint, key):
    base = endpoint.rstrip("/")
    if not base.endswith("/openai/v1"):
        base = f"{base}/openai/v1"
    return OpenAI(base_url=f"{base}/", api_key=key)


def generate(api, deployment, query, out_path, orientation="landscape",
             quality="medium", style="", timeout=180):
    """Generate one scene image. Returns a provenance dict.

    The style prefix matters more than it looks: without it twelve
    independently generated images have twelve different looks and the
    video reads as a collage rather than one piece.
    """
    prompt = f"{style.strip()}. {query}".strip(". ") if style else query

    result = api.with_options(timeout=timeout).images.generate(
        model=deployment,
        prompt=prompt,
        size=SIZES.get(orientation, SIZES["landscape"]),
        quality=quality,
        n=1,
    )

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
