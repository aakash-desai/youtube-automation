"""Scene imagery from Openverse (CC-licensed, no API key).

Stock *video* turned out to be the fragile part of this pipeline: Pexels
paused new API key issuance on 1 October 2026, and Pixabay rate-limits
shared outgoing IP ranges, which is what a CI runner is. Both failures cost
a whole day's video.

Openverse needs no key, no signup and no secret. It serves stills rather
than clips, so render.still_clip gives them motion with a slow pan-and-zoom.

Anonymous limits are 20 requests/minute and 200/day; one run makes about a
dozen. page_size is capped at 20 without a key -- asking for more returns
401, not a truncated page.
"""

import requests

SEARCH = "https://api.openverse.org/v1/images/"

# cc0 and pdm are public domain; by only requires credit, which main.py
# writes into the video description. Deliberately excludes by-sa, whose
# share-alike terms would attach to the finished video, and any nc licence.
LICENSES = "cc0,pdm,by"

# Anonymous callers may not exceed this; a larger value is rejected outright.
PAGE_SIZE = 20

# Below this the upscale needed for a 1920-wide frame turns to mush.
MIN_WIDTH = 900

# Identifies the client without revealing anything about who is running it.
HEADERS = {"User-Agent": "yt-autopilot/1.0 (automated video pipeline)"}


def _usable(result, orientation):
    width, height = result.get("width") or 0, result.get("height") or 0
    if not result.get("url") or width < MIN_WIDTH:
        return False
    if orientation == "landscape":
        return width >= height
    if orientation == "portrait":
        return height >= width
    return True


def fetch_image(query, out_path, orientation, used_ids):
    """Download a CC image matching query.

    Returns a provenance dict: id, credit, licence, and the Openverse and
    upstream URLs. That record is what makes a copyright dispute winnable
    months later, so it is kept rather than just the credit line.

    Raises LookupError if nothing usable is found, which main.py handles by
    retrying with a generic query.
    """
    r = requests.get(
        SEARCH,
        params={
            "q": query,
            "license": LICENSES,
            "page_size": PAGE_SIZE,
            "mature": "false",
        },
        headers=HEADERS,
        timeout=60,
    )
    if r.status_code == 429:
        raise LookupError("Openverse rate limit (20/min, 200/day)")
    r.raise_for_status()
    results = r.json().get("results", [])

    if not results:
        raise LookupError(f"no Openverse result for {query!r}")

    # Prefer an image we have not used yet, but reusing one beats failing
    # the whole run over a single scene.
    pool = [x for x in results if x["id"] not in used_ids] or results
    candidates = [x for x in pool if _usable(x, orientation)]

    if not candidates:
        raise LookupError(f"no {orientation} image for {query!r}")

    # Source URLs point at Flickr and similar, where links rot, so fall
    # through the list rather than trusting the first hit to resolve.
    errors = []
    for item in candidates:
        try:
            with requests.get(
                item["url"], headers=HEADERS, stream=True, timeout=120
            ) as resp:
                resp.raise_for_status()
                with open(out_path, "wb") as fh:
                    for chunk in resp.iter_content(1 << 20):
                        fh.write(chunk)
        except requests.RequestException as exc:
            errors.append(f"{item['id']}: {type(exc).__name__}")
            continue
        return {
            "id": item["id"],
            "credit": _credit(item),
            "licence": f"{item.get('license', '')} {item.get('license_version', '')}".strip(),
            "openverse": item.get("detail_url") or f"{SEARCH}{item['id']}/",
            "source": item.get("foreign_landing_url") or item["url"],
            "query": query,
        }

    raise LookupError(
        f"every candidate for {query!r} failed to download ({'; '.join(errors[:3])})"
    )


def _credit(item):
    """One credit line. Openverse supplies a ready-made attribution string."""
    attribution = (item.get("attribution") or "").strip()
    if attribution:
        # It arrives as a full sentence, sometimes spanning lines.
        return " ".join(attribution.split())

    title = item.get("title") or "Untitled"
    creator = item.get("creator") or "unknown"
    licence = (item.get("license") or "").upper()
    version = item.get("license_version") or ""
    return f'"{title}" by {creator} is licensed under CC {licence} {version}'.strip()
