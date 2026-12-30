"""The highest-rated episodes of the most popular anime, from MyAnimeList.

Read through Jikan (api.jikan.moe), the free, keyless, unofficial
MyAnimeList API. MyAnimeList users score individual episodes, and an
episode that a big show's own fans rate above all its others is a
ready-made topic: the audience already knows it and already has
feelings about it.

Ratings, not views. No streaming service publishes per-episode view
counts, so "most watched episode" is not something any API can answer.

Like demand.py this is an extra signal, never a reason to lose a run:
any failure returns an empty list and the run carries on as before.

Jikan does not answer GitHub's runners at all -- IPv4 times out and IPv6
is refused, checked from a runner on 30 Dec 2026 -- so in CI this always
returns nothing, and the script prompt asks the model for a series' most
famous, highest-rated episodes itself. It still works anywhere else.
"""

import time

import requests

API = "https://api.jikan.moe/v4"

# Jikan allows ~3 requests a second and 60 a minute per IP. A second
# between calls keeps a run comfortably under both.
PAUSE = 1.0


def _get(path, **params):
    response = requests.get(f"{API}/{path}", params=params, timeout=20)
    response.raise_for_status()
    return response.json().get("data") or []


def top_episodes(shows=15, limit=12, covered=(), title=None):
    """Best-scored episodes across the `shows` most popular anime.

    Each result is {"key", "anime", "episode", "title", "score"}, best
    first. `key` is "<anime id>:<episode number>" and `covered` is the
    keys already used, so the same top episode is not picked every run
    -- the list barely changes week to week, which is exactly why it
    has to be excluded by key rather than left to the script model.

    Recap and filler episodes are skipped: a fan favourite is never a
    recap, and a high score on one is usually a handful of votes. Only
    the first page of episodes is read (100), which leaves the late arcs
    of very long shows like One Piece out -- acceptable for one call per
    show.
    """
    covered = set(covered)
    try:
        popular = (_get("anime", q=title, limit=1, order_by="members", sort="desc")
                   if title else
                   _get("top/anime", filter="bypopularity", limit=shows))
    except (requests.RequestException, ValueError) as exc:
        print(f"[episodes] could not read the popular list: {exc}")
        return []

    found = []
    for show in popular:
        time.sleep(PAUSE)
        title = show.get("title_english") or show.get("title")
        try:
            episodes = _get(f"anime/{show['mal_id']}/episodes")
        except (requests.RequestException, ValueError) as exc:
            print(f"[episodes] {title}: {exc}")
            continue
        for ep in episodes:
            key = f"{show['mal_id']}:{ep.get('mal_id')}"
            # Jikan reports an unrated episode as 0 or null.
            if (not ep.get("score") or ep.get("recap") or ep.get("filler")
                    or key in covered):
                continue
            found.append({"key": key, "anime": title,
                          "episode": ep.get("mal_id"),
                          "title": ep.get("title") or "",
                          "score": float(ep["score"])})

    found.sort(key=lambda e: e["score"], reverse=True)
    print(f"[episodes] {len(found)} rated episodes across "
          f"{len(popular)} shows, {len(covered)} already covered")
    return found[:limit]
