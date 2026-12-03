"""Stock footage from Pixabay (free: 100 requests/minute).

Pexels paused new API key issuance on 1 October 2026 with no reopening date,
so this targets Pixabay, which still issues keys instantly.

Two differences from the Pexels API worth knowing:
  - the video endpoint has no orientation filter, so landscape vs portrait is
    chosen client-side from each rendition's dimensions;
  - a hit always carries all four renditions, but missing ones come back as
    {"url": "", "width": 0} rather than being left out.
"""

import time

import requests

SEARCH = "https://pixabay.com/api/videos/"

# Waits before each attempt. Pixabay rate-limits shared outgoing IP ranges
# as well as individual keys, so a CI runner can be told "rate limit
# exceeded" while its own key still reports quota remaining. A few seconds
# clears it; giving up loses the scene and fails the whole run.
RETRY_WAITS = (0, 1, 3, 8)

# Pixabay's rendition names. large is usually 1920x1080, tiny 640x360.
QUALITIES = ("large", "medium", "small", "tiny")

# Matches the long-form render target; anything wider is downscaled cleanly.
PREFERRED_WIDTH = 1920


def _renditions(hit, orientation):
    """Usable renditions for one hit, widest first.

    Pixabay pads absent renditions with an empty url and zero dimensions, so
    those have to be filtered rather than trusted.
    """
    usable = []
    for name in QUALITIES:
        f = (hit.get("videos") or {}).get(name) or {}
        if not (f.get("url") and f.get("width") and f.get("height")):
            continue
        if orientation == "landscape" and f["width"] < f["height"]:
            continue
        if orientation == "portrait" and f["height"] < f["width"]:
            continue
        usable.append(f)
    return sorted(usable, key=lambda f: f["width"], reverse=True)


def _best(renditions):
    """Smallest rendition at least PREFERRED_WIDTH wide, else the widest."""
    big_enough = [f for f in renditions if f["width"] >= PREFERRED_WIDTH]
    return min(big_enough, key=lambda f: f["width"]) if big_enough else renditions[0]


def _search(api_key, query):
    """Query Pixabay, retrying through 429s. Returns the hit list."""
    remaining = "?"
    for wait in RETRY_WAITS:
        if wait:
            time.sleep(wait)
        r = requests.get(
            SEARCH,
            params={
                "key": api_key,
                "q": query,
                "per_page": 30,
                "video_type": "film",
                "safesearch": "true",
            },
            timeout=60,
        )
        if r.status_code != 429:
            r.raise_for_status()
            return r.json().get("hits", [])
        remaining = r.headers.get("X-RateLimit-Remaining", "?")
        print(f"[visuals] Pixabay 429 (key quota left: {remaining}), retrying")

    # Quota left on the key but still refused means the limit is on the
    # runner's IP range, not on us.
    raise LookupError(
        f"Pixabay rate limit persisted after {len(RETRY_WAITS)} tries "
        f"(key quota left: {remaining})"
    )


def fetch_clip(api_key, query, out_path, orientation, min_seconds, used_ids):
    """Download a stock clip matching query. Returns the Pixabay video id.

    Prefers clips at least min_seconds long so the scene does not visibly
    loop, and skips anything already used elsewhere in this video.
    """
    hits = _search(api_key, query)

    if not hits:
        raise LookupError(f"no Pixabay result for {query!r}")

    # Prefer a clip we have not used yet, but reusing one is far better than
    # failing the whole run over a single scene.
    pool = [h for h in hits if h["id"] not in used_ids] or hits
    long_enough = [h for h in pool if h.get("duration", 0) >= min_seconds]

    for hit in long_enough + pool:
        renditions = _renditions(hit, orientation)
        if not renditions:
            continue  # nothing in the right orientation, try the next hit
        best = _best(renditions)

        with requests.get(best["url"], stream=True, timeout=300) as resp:
            resp.raise_for_status()
            with open(out_path, "wb") as fh:
                for chunk in resp.iter_content(1 << 20):
                    fh.write(chunk)
        return hit["id"]

    raise LookupError(f"no {orientation} footage for {query!r}")
