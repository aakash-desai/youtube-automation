"""Stock footage from Pexels (free tier: 200 requests/hour)."""

import requests

SEARCH = "https://api.pexels.com/videos/search"


def fetch_clip(api_key, query, out_path, orientation, min_seconds, used_ids):
    """Download a stock clip matching query. Returns the Pexels video id.

    Prefers clips at least min_seconds long so the scene does not visibly
    loop, and skips anything already used elsewhere in this video.
    """
    r = requests.get(
        SEARCH,
        headers={"Authorization": api_key},
        params={"query": query, "per_page": 15, "orientation": orientation},
        timeout=60,
    )
    r.raise_for_status()
    videos = r.json().get("videos", [])

    if not videos:
        raise LookupError(f"no Pexels result for {query!r}")

    # Prefer a clip we have not used yet, but reusing one is far better than
    # failing the whole run over a single scene.
    pool = [v for v in videos if v["id"] not in used_ids] or videos
    long_enough = [v for v in pool if v.get("duration", 0) >= min_seconds]
    video = (long_enough or pool)[0]

    files = [f for f in video["video_files"] if f.get("width")]
    # Smallest file at least 1920 wide, else the largest available.
    hd = sorted((f for f in files if f["width"] >= 1920), key=lambda f: f["width"])
    best = hd[0] if hd else max(files, key=lambda f: f["width"])

    with requests.get(best["link"], stream=True, timeout=300) as resp:
        resp.raise_for_status()
        with open(out_path, "wb") as fh:
            for chunk in resp.iter_content(1 << 20):
                fh.write(chunk)

    return video["id"]
