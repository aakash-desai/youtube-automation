"""Real stock footage, free, from Pexels with Pixabay as a second source.

Generated images are on-topic but they do not move; stock video moves but
is generic. Neither is free *and* both, so the pipeline tries footage
first and falls back to a generated still, which is the combination that
needs no payment card.

Both providers are free and need a key. Note the keys are per-account and
their sites are commonly blocked on corporate networks -- registering from
a phone and storing the key as a GitHub secret works fine, because only
the Actions runner ever calls these.
"""

from pathlib import Path

import requests

PEXELS = "https://api.pexels.com/videos/search"
PIXABAY = "https://pixabay.com/api/videos/"

# Enough candidates to skip the ones that are the wrong shape or too
# short, without pulling a huge response.
PAGE = 15

# Below this a clip is not worth cutting to -- it would have to loop more
# than once inside a single scene segment and the repeat becomes obvious.
MIN_SECONDS = 4

HEADERS = {"User-Agent": "yt-autopilot/1.0 (automated video pipeline)"}


def _wants_landscape(orientation):
    return orientation != "portrait"


def _pexels(key, query, orientation, timeout):
    r = requests.get(
        PEXELS,
        params={"query": query, "per_page": PAGE,
                "orientation": "landscape" if _wants_landscape(orientation)
                               else "portrait"},
        headers={**HEADERS, "Authorization": key},
        timeout=timeout,
    )
    if not r.ok:
        raise LookupError(f"pexels HTTP {r.status_code}")

    found = []
    for v in r.json().get("videos", []):
        if v.get("duration", 0) < MIN_SECONDS:
            continue
        # Prefer the largest file that is still no wider than 1920: the 4K
        # renditions are 100MB+ and get scaled straight back down.
        files = [f for f in v.get("video_files", [])
                 if f.get("link") and (f.get("width") or 0) <= 1920]
        if not files:
            continue
        best = max(files, key=lambda f: (f.get("width") or 0))
        if _wants_landscape(orientation) != ((best.get("width") or 0)
                                             >= (best.get("height") or 1)):
            continue
        found.append({"id": f"pexels:{v['id']}", "url": best["link"],
                      "credit": f"{v.get('user', {}).get('name', 'Pexels')} (Pexels)",
                      "source": v.get("url", "")})
    return found


def _pixabay(key, query, orientation, timeout):
    r = requests.get(
        PIXABAY,
        params={"key": key, "q": query, "per_page": PAGE},
        headers=HEADERS,
        timeout=timeout,
    )
    if not r.ok:
        raise LookupError(f"pixabay HTTP {r.status_code}")

    found = []
    for hit in r.json().get("hits", []):
        if hit.get("duration", 0) < MIN_SECONDS:
            continue
        # Pixabay has no orientation filter, so shape is checked here.
        for name in ("large", "medium", "small"):
            v = (hit.get("videos") or {}).get(name) or {}
            w, h = v.get("width") or 0, v.get("height") or 1
            if not v.get("url") or w > 1920:
                continue
            if _wants_landscape(orientation) != (w >= h):
                continue
            found.append({"id": f"pixabay:{hit['id']}", "url": v["url"],
                          "credit": f"{hit.get('user', 'Pixabay')} (Pixabay)",
                          "source": hit.get("pageURL", "")})
            break
    return found


def fetch_clip(keys, query, out_path, orientation="landscape",
               used_ids=(), timeout=120):
    """Download one stock clip for `query`. Returns a provenance dict.

    `keys` is {"pexels": ..., "pixabay": ...}; either may be missing.
    Raises LookupError when no provider has a usable clip, which is the
    caller's signal to fall back to a generated still.
    """
    candidates = []
    for name, search in (("pexels", _pexels), ("pixabay", _pixabay)):
        key = (keys or {}).get(name)
        if not key:
            continue
        try:
            candidates.extend(search(key, query, orientation, timeout))
        except (LookupError, requests.RequestException, ValueError) as exc:
            # One provider being down or rate limited is not fatal while
            # the other, or the generated-image fallback, remains.
            print(f"[footage] {name}: {exc}")

    for item in candidates:
        if item["id"] in used_ids:
            continue
        try:
            data = requests.get(item["url"], headers=HEADERS, timeout=timeout)
            data.raise_for_status()
        except requests.RequestException as exc:
            print(f"[footage] download failed for {item['id']}: {exc}")
            continue
        Path(out_path).write_bytes(data.content)
        return {**item, "query": query, "footage": True}

    raise LookupError(f"no stock footage for {query!r}")
