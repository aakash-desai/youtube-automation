"""Generated video clips from Replicate, for the monthly animated run.

Everything else in this pipeline is free. This is not: it bills a real
card per second of output, so it is deliberately kept apart from the
daily path and off by default. Without REPLICATE_API_TOKEN nothing here
is reachable and the pipeline behaves exactly as before.

Why Replicate and not Azure: Azure's only video model is deprecated and
cannot be deployed, GPU quota is zero in every modern family, and every
other video entry in the catalogue bills through Azure Marketplace,
which a Visual Studio credit excludes. There is no way to spend the
monthly credit on video, so video needs a different account entirely.

Clips come back 5-10 seconds long. Nothing here tries to hide that a
longer video is several generations stitched together -- a subject in
one clip will not match the subject in the next, which is why this
suits short, loosely-connected cute footage and not a narrative.
"""

import time
from pathlib import Path

import requests

API = "https://api.replicate.com/v1"

# A runaway loop here costs money rather than time, which no other part
# of this pipeline can do. This is the backstop: the caller's own count
# is checked against it and a run that somehow asks for more stops
# rather than spends.
MAX_CLIPS_PER_RUN = 6

# Generation takes minutes, not seconds.
POLL_SECONDS = 5
TIMEOUT_SECONDS = 900

_spent_clips = 0


def reset_budget():
    """Called once per run, so the cap is per run and not per process."""
    global _spent_clips
    _spent_clips = 0


def estimate_cost(clips, seconds, rate):
    """What this run is about to spend, in dollars."""
    return clips * seconds * rate


def _post(token, model, payload, timeout):
    response = requests.post(
        f"{API}/models/{model}/predictions",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
        json={"input": payload}, timeout=timeout,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"replicate {response.status_code}: "
                           f"{response.text[:200]}")
    return response.json()


def _await(token, prediction, timeout):
    """Poll until the prediction finishes, fails, or runs out of time."""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while prediction.get("status") not in ("succeeded", "failed", "canceled"):
        if time.monotonic() > deadline:
            raise RuntimeError("replicate timed out")
        time.sleep(POLL_SECONDS)
        response = requests.get(
            f"{API}/predictions/{prediction['id']}",
            headers={"Authorization": f"Bearer {token}"}, timeout=timeout,
        )
        response.raise_for_status()
        prediction = response.json()

    if prediction["status"] != "succeeded":
        raise RuntimeError(
            f"replicate {prediction['status']}: "
            f"{str(prediction.get('error'))[:200]}")
    return prediction


def clip(token, model, prompt, out_path, seconds=5, resolution="720p",
         aspect_ratio="9:16", timeout=60):
    """One generated clip. Returns a provenance dict like the other sources.

    Raises RuntimeError rather than falling back: the caller decides
    whether a still is an acceptable substitute, because here the
    alternative to a clip is not another clip, it is not paying.
    """
    global _spent_clips
    if _spent_clips >= MAX_CLIPS_PER_RUN:
        raise RuntimeError(
            f"clip budget spent ({MAX_CLIPS_PER_RUN} this run)")

    prediction = _await(token, _post(token, model, {
        "prompt": prompt,
        "duration": seconds,
        "resolution": resolution,
        "aspect_ratio": aspect_ratio,
    }, timeout), timeout)
    _spent_clips += 1

    url = prediction.get("output")
    if isinstance(url, list):
        url = url[0] if url else None
    if not url:
        raise RuntimeError("replicate returned no video")

    data = requests.get(url, timeout=timeout * 4)
    data.raise_for_status()
    Path(out_path).write_bytes(data.content)
    return {
        "id": f"replicate:{prediction['id']}",
        "credit": "",            # generated: no third party holds rights
        "licence": "generated",
        "source": "",
        "query": prompt,
        "generated": True,
        "animated": True,
    }
