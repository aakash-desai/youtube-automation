"""Official anime screenshots and manga panels of a character, from the
series' Fandom wiki.

By request: anime videos use the characters' real images rather than
generated look-alikes. Every big series has a Fandom wiki whose character
pages carry the anime and manga versions of that character, and Fandom
runs a standard MediaWiki API on each wiki with no key.

Like episodes.py, a failure never loses a run: it returns what it found,
possibly nothing, and the caller falls back to a generated clip.
"""

import re

import requests

TIMEOUT = 20
AGENT = "yt-autopilot/1.0 (+https://github.com/aakash-desai/youtube-automation)"
# Files on a character page that are never a picture of the character.
SKIP = re.compile(r"icon|symbol|flag|logo|signature|jolly|emblem|sticker|"
                  r"chibi|map|kanji|card|sprite|portrait_frame|\.svg|\.gif",
                  re.I)


def _subdomains(show, override=None):
    """Likely wiki subdomains for a series, tried in order."""
    if override:
        return [override]
    base = re.sub(r":.*$", "", show)            # "Frieren: Beyond..." -> "Frieren"
    words = re.findall(r"[a-z0-9]+", base.lower())
    return list(dict.fromkeys(["".join(words), "-".join(words)]))


def _api(sub, agent, **params):
    r = requests.get(f"https://{sub}.fandom.com/api.php",
                     params={"format": "json", **params},
                     headers={"User-Agent": agent}, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    # MediaWiki reports a bad request as 200 with an "error" object and
    # no "query"; say what it was instead of a bare KeyError.
    if "error" in data:
        raise ValueError(f"api error: {data['error'].get('info', data['error'])}")
    return data


def find(show, character, agent, want=8, override=None):
    """Up to `want` image URLs of `character`, manga and anime mixed.

    Returns [{"url", "width", "height", "kind"}], kind being "manga",
    "anime" or "other" from the file name.
    """
    for sub in _subdomains(show, override):
        try:
            hits = _api(sub, agent, action="query", list="search",
                        srsearch=character, srlimit=1)["query"]["search"]
            if not hits:
                continue
            page = hits[0]["title"].split("/")[0]
            # Many wikis keep most pictures on a /Gallery subpage.
            files = _api(sub, agent, action="query",
                         titles=f"{page}|{page}/Gallery",
                         prop="images", imlimit=500)
            pages = files["query"]["pages"].values()
            names = list(dict.fromkeys(
                i["title"] for p in pages for i in p.get("images", [])
                if not SKIP.search(i["title"])))
            if not names:
                continue
            found = []
            for i in range(0, len(names), 50):
                info = _api(sub, agent, action="query",
                            titles="|".join(names[i:i + 50]),
                            prop="imageinfo", iiprop="url|size|mime")
                for p in info["query"]["pages"].values():
                    ii = (p.get("imageinfo") or [{}])[0]
                    if (ii.get("mime") in ("image/png", "image/jpeg")
                            and min(ii.get("width", 0), ii.get("height", 0)) >= 400):
                        title = p["title"].lower()
                        kind = ("manga" if "manga" in title else
                                "anime" if "anime" in title else "other")
                        found.append({"url": ii["url"], "width": ii["width"],
                                      "height": ii["height"], "kind": kind,
                                      "title": p["title"]})
            # Manga and anime versions first, then the biggest of the rest.
            found.sort(key=lambda f: (f["kind"] == "other",
                                      -f["width"] * f["height"]))
            print(f"[official] {sub}.fandom.com / {page}: {len(found)} images")
            return found[:want]
        except (requests.RequestException, ValueError, KeyError) as exc:
            print(f"[official] {sub}.fandom.com: {str(exc)[:100]}")
    return []


def download(url, out, agent):
    r = requests.get(url, headers={"User-Agent": agent}, timeout=TIMEOUT)
    r.raise_for_status()
    out.write_bytes(r.content)
    return out
