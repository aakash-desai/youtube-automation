"""Real stock footage, free: Wikimedia Commons, Pexels and Pixabay.

Generated images are on-topic but they do not move; stock video moves but
is generic. Nothing free is both, so the pipeline tries footage first and
falls back to a generated still, which is the combination that needs no
payment card.

Commons is the only one of the three that needs no key, no account and no
approval, which is why it is here: as of December 2026 Pexels has paused
new API key issuance, and Pixabay rate-limits whole regions regardless of
which machine asks. The keyed providers stay wired up because their
libraries are better matched to modern topics if a key ever arrives, and
because they cost nothing when their keys are absent.

Commons does ask for one thing in exchange: its User-Agent policy requires
automated clients to identify themselves. See CONTACT below.
"""

from pathlib import Path

import requests

PEXELS = "https://api.pexels.com/videos/search"
PIXABAY = "https://pixabay.com/api/videos/"
COMMONS = "https://commons.wikimedia.org/w/api.php"

# Licences accepted from Commons. Share-alike is excluded deliberately:
# cutting a BY-SA clip into a video arguably makes the whole video a
# derivative that must also be BY-SA, which does not sit well with a
# monetised channel. NC is excluded for the same reason. This matches the
# filter visuals.py already applies to Openverse stills.
COMMONS_OK = ("public domain", "cc0", "cc by 1.0", "cc by 2.0",
              "cc by 2.5", "cc by 3.0", "cc by 4.0")

# Commons hosts 4K files that are hundreds of megabytes and get scaled
# straight back down to 1080p.
MAX_BYTES = 80 * 1024 * 1024

# Enough candidates to skip the ones that are the wrong shape or too
# short, without pulling a huge response.
PAGE = 15

# Below this a clip is not worth cutting to -- it would have to loop more
# than once inside a single scene segment and the repeat becomes obvious.
MIN_SECONDS = 4

# How far a clip may be enlarged to fill the frame. Commons carries a lot
# of genuinely old, genuinely small footage, and nothing in its metadata
# says "this looks bad" -- only the pixel count does. At 1920x1080 this
# keeps 720p and 960x720 and rejects 640x480, which would need 2.25x and
# arrives on screen visibly soft.
#
# A rejected clip is not a lost shot: the scene falls back to a generated
# still, which is sharp. Trading a mushy moving shot for a crisp still is
# the right way round.
MAX_UPSCALE = 2.0

# Wikimedia's User-Agent policy requires automated clients to identify
# themselves with a way to reach whoever runs them. A generic agent is
# answered with 429 on every file download; the same request with a
# contact URL returns 200. Set `footage.contact` in config.yaml to a
# public URL you are happy to publish -- the project's own repository is
# the usual choice. Left empty, Commons downloads will fail and every
# shot falls back to a generated still.
CONTACT = ""


def _headers():
    agent = "yt-autopilot/1.0"
    if CONTACT:
        agent = f"{agent} (+{CONTACT})"
    return {"User-Agent": agent}


def _wants_landscape(orientation):
    return orientation != "portrait"


def _pexels(key, query, orientation, timeout):
    r = requests.get(
        PEXELS,
        params={"query": query, "per_page": PAGE,
                "orientation": "landscape" if _wants_landscape(orientation)
                               else "portrait"},
        headers={**_headers(), "Authorization": key},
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
                      "source": v.get("url", ""),
                      "width": best.get("width") or 0,
                      "height": best.get("height") or 0})
    return found


def _pixabay(key, query, orientation, timeout):
    r = requests.get(
        PIXABAY,
        params={"key": key, "q": query, "per_page": PAGE},
        headers=_headers(),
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
                          "source": hit.get("pageURL", ""),
                          "width": w, "height": h})
            break
    return found


def _strip_html(text):
    """Commons returns attribution as an HTML anchor."""
    out, depth = [], 0
    for ch in text or "":
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return " ".join("".join(out).split())


def _commons(_key, query, orientation, timeout):
    """Wikimedia Commons. No key, no account, no rate-limit tier.

    The one provider that needs no registration at all, which matters
    because Pexels has paused key issuance and Pixabay refuses some
    regions outright.
    """
    r = requests.get(
        COMMONS,
        params={
            "action": "query", "format": "json",
            "generator": "search",
            "gsrsearch": f"filetype:video {query}",
            "gsrnamespace": 6, "gsrlimit": PAGE,
            "prop": "imageinfo",
            "iiprop": "url|size|mime|extmetadata",
        },
        headers=_headers(),
        timeout=timeout,
    )
    if not r.ok:
        raise LookupError(f"commons HTTP {r.status_code}")

    pages = (r.json().get("query") or {}).get("pages") or {}
    found = []
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        licence = (meta.get("LicenseShortName", {}).get("value") or "").lower()
        if not any(ok in licence for ok in COMMONS_OK):
            continue
        if (info.get("size") or 0) > MAX_BYTES:
            continue
        w, h = info.get("width") or 0, info.get("height") or 1
        if not info.get("url") or not w:
            continue
        if _wants_landscape(orientation) != (w >= h):
            continue
        author = _strip_html(meta.get("Artist", {}).get("value", "")) or "Wikimedia Commons"
        found.append({
            "id": f"commons:{page.get('pageid')}",
            "url": info["url"],
            "credit": f"{author} ({meta.get('LicenseShortName', {}).get('value', 'CC')}, via Wikimedia Commons)",
            "source": page.get("title", ""),
            "width": w, "height": h,
        })
    return found


# Keyed providers first when their keys exist -- their libraries are
# better matched to modern topics -- then the keyless archive.
PROVIDERS = (("pexels", _pexels), ("pixabay", _pixabay), ("commons", _commons))

# Providers that need no key, so they are always tried.
KEYLESS = {"commons"}


def _rank(candidates, width, height):
    """Drop clips too small to enlarge cleanly, best remaining first.

    Two things decide how a clip lands on screen, and neither is what
    the search ranked it by:

    `upscale` is how far it must be enlarged to fit, which sets how soft
    it looks. `bars` is how far its shape is from the target's, which
    sets how much blurred filler shows down the sides.

    Sorting on both means a 1080p 16:9 clip beats a 720p 4:3 one even if
    Commons listed the 4:3 first -- which it often does, because its
    search ranks by text relevance and knows nothing about either.
    """
    scored = []
    for item in candidates:
        w, h = item.get("width") or 0, item.get("height") or 0
        if not w or not h:
            continue
        upscale = min(width / w, height / h)
        if upscale > MAX_UPSCALE:
            continue
        bars = abs((w / h) - (width / height))
        scored.append((max(upscale, 1.0), bars, item))

    scored.sort(key=lambda s: (round(s[0], 2), round(s[1], 2)))
    return [item for _, _, item in scored]


def fetch_clip(keys, query, out_path, orientation="landscape",
               used_ids=(), timeout=120, width=1920, height=1080):
    """Download one stock clip for `query`. Returns a provenance dict.

    `keys` is {"pexels": ..., "pixabay": ...}; either may be missing.
    `width`/`height` are the video being built, used to reject clips too
    small to enlarge cleanly and to prefer ones that need no filler.

    Raises LookupError when no provider has a usable clip, which is the
    caller's signal to fall back to a generated still.
    """
    candidates = []
    for name, search in PROVIDERS:
        key = (keys or {}).get(name)
        if not key and name not in KEYLESS:
            continue
        try:
            candidates.extend(search(key, query, orientation, timeout))
        except (LookupError, requests.RequestException, ValueError) as exc:
            # One provider being down or rate limited is not fatal while
            # another, or the generated-image fallback, remains.
            print(f"[footage] {name}: {exc}")

    found = len(candidates)
    candidates = _rank(candidates, width, height)
    if found and not candidates:
        print(f"[footage] {found} hit(s) for {query!r}, all too small to use")

    for item in candidates:
        if item["id"] in used_ids:
            continue
        try:
            data = requests.get(item["url"], headers=_headers(), timeout=timeout)
            data.raise_for_status()
        except requests.RequestException as exc:
            print(f"[footage] download failed for {item['id']}: {exc}")
            continue
        Path(out_path).write_bytes(data.content)
        return {**item, "query": query, "footage": True}

    raise LookupError(f"no stock footage for {query!r}")
