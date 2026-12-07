"""Pick a topic from videos that beat their own channel's baseline.

The trending chart tells you which channels are big, not which topics work.
A video with 400k views on a channel that normally does 2M is a flop; one
with 80k on a channel that normally does 10k is a signal worth copying.

So instead of reading raw view counts, every candidate is measured against
the median of its own channel's recent uploads. What survives is a list of
topics that out-performed the channel that published them.

Falls back to plain trending titles if nothing clears the bar, so an
unattended run still produces a video instead of losing the day.
"""

import re
import statistics

import requests

API = "https://www.googleapis.com/youtube/v3"

# YouTube's own cutoff for what counts as a Short.
SHORT_MAX_SECONDS = 60

_DURATION = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def _get(api_key, path, **params):
    """One Data API call, surfacing Google's error message on failure."""
    params["key"] = api_key
    r = requests.get(f"{API}/{path}", params=params, timeout=30)
    if not r.ok:
        try:
            detail = r.json()["error"]["message"]
        except (ValueError, KeyError):
            detail = r.text[:200]
        raise RuntimeError(f"youtube {path}: {detail}")
    return r.json()


def _seconds(iso):
    """ISO-8601 duration -> seconds. Unparseable values sort as long-form."""
    m = _DURATION.match(iso or "")
    if not m:
        return SHORT_MAX_SECONDS + 1
    h, mins, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mins * 60 + s


def _trending(api_key, cfg):
    """Most-viewed trending videos in the configured region and category."""
    params = {
        "part": "snippet,statistics",
        "chart": "mostPopular",
        "regionCode": cfg["region"],
        "maxResults": min(cfg["candidates"], 50),
    }
    # categoryId=0 means "all categories", which the API rejects as a filter.
    if cfg.get("category_id") and cfg["category_id"] != "0":
        params["videoCategoryId"] = cfg["category_id"]

    items = _get(api_key, "videos", **params).get("items", [])
    items.sort(key=lambda v: int(v["statistics"].get("viewCount", 0)), reverse=True)
    return items


def _resolve_handles(api_key, handles):
    """@handle -> channel id. The API has no batch form for handles."""
    ids = []
    for handle in handles:
        items = _get(
            api_key, "channels", part="id", forHandle=handle.lstrip("@")
        ).get("items", [])
        if items:
            ids.append(items[0]["id"])
        else:
            print(f"[research] no such channel: {handle}")
    return ids


def _uploads_playlists(api_key, channel_ids):
    """channel id -> uploads playlist id, 50 channels per request."""
    found = {}
    for i in range(0, len(channel_ids), 50):
        batch = channel_ids[i:i + 50]
        items = _get(
            api_key, "channels",
            part="snippet,contentDetails", id=",".join(batch), maxResults=50,
        ).get("items", [])
        for c in items:
            found[c["id"]] = (
                c["snippet"]["title"],
                c["contentDetails"]["relatedPlaylists"]["uploads"],
            )
    return found


def _video_stats(api_key, video_ids):
    out = []
    for i in range(0, len(video_ids), 50):
        batch = video_ids[i:i + 50]
        items = _get(
            api_key, "videos",
            part="snippet,statistics,contentDetails,liveStreamingDetails",
            id=",".join(batch), maxResults=50,
        ).get("items", [])
        for v in items:
            # Live and upcoming streams have no meaningful duration or views.
            if v["snippet"].get("liveBroadcastContent") not in (None, "none"):
                continue
            # An *ended* stream reports liveBroadcastContent "none" and looks
            # like an ordinary upload. A 24/7 loop accumulates views for days
            # and lands at 20x the channel's median with no topic behind it.
            # liveStreamingDetails is present only on broadcasts, so it is
            # the reliable signal; the part costs no extra quota.
            if v.get("liveStreamingDetails"):
                continue
            out.append({
                "id": v["id"],
                "title": v["snippet"]["title"],
                "channel": v["snippet"]["channelTitle"],
                "views": int(v["statistics"].get("viewCount", 0)),
                "seconds": _seconds(v["contentDetails"].get("duration")),
            })
    return out


def _recent_uploads(api_key, playlist_id, limit):
    items = _get(
        api_key, "playlistItems",
        part="contentDetails", playlistId=playlist_id,
        maxResults=min(limit, 50),
    ).get("items", [])
    ids = [i["contentDetails"]["videoId"] for i in items]
    return _video_stats(api_key, ids) if ids else []


def _outliers_for_channel(videos, cfg):
    """Videos beating the median of their own channel AND their own format.

    A channel posting both Shorts and long-form has a bimodal view
    distribution -- a Short routinely pulls many times a long-form upload on
    the same channel. Pooling them into one median would mark every Short an
    outlier and every long-form a flop, so each video is compared only with
    uploads of its own format.
    """
    buckets = {"short": [], "long": []}
    for v in videos:
        kind = "short" if v["seconds"] <= SHORT_MAX_SECONDS else "long"
        v["format"] = kind
        buckets[kind].append(v)

    found = []
    for kind, group in buckets.items():
        # Too few uploads and the median is noise, not a baseline.
        if len(group) < cfg["min_bucket"]:
            continue
        baseline = statistics.median(v["views"] for v in group)
        # A channel whose median is a handful of views makes everything an
        # outlier by ratio alone.
        if baseline < cfg["min_baseline"]:
            continue
        for v in group:
            multiple = v["views"] / baseline
            if multiple >= cfg["multiple"]:
                found.append({**v, "multiple": round(multiple, 1),
                              "baseline": int(baseline)})
    return found


# At most this many candidates from any one channel. Without it a single
# prolific channel fills the shortlist and the model has one theme to pick
# from dressed up as several.
PER_CHANNEL = 3


def _shortlist(outliers, limit):
    """Strongest first, one entry per title, capped per channel.

    Channels re-upload under identical titles -- daily stream VODs, episodic
    series -- so the same title can occupy half the shortlist at three
    different multiples while offering the model exactly one idea.
    """
    seen, per_channel, kept = set(), {}, []
    for v in outliers:
        title = " ".join(v["title"].lower().split())
        if title in seen:
            continue
        if per_channel.get(v["channel"], 0) >= PER_CHANNEL:
            continue
        seen.add(title)
        per_channel[v["channel"]] = per_channel.get(v["channel"], 0) + 1
        kept.append(v)
        if len(kept) >= limit:
            break
    return kept


# Below this many on-format outliers, filtering would leave too thin a
# list to pick a good topic from, so the rest are kept as backup.
MIN_PREFERRED = 5


def _prefer_format(outliers, want, limit):
    """Put outliers of the wanted format first.

    A channel making Shorts wants to know what is working as a Short.
    Those are a different thing from long-form hits: they peak faster,
    they turn over faster, and the same subject can carry one format and
    not the other.

    This sorts rather than filters. A hard filter on a thin day would cut
    the list to two candidates and force a weak topic, which is worse
    than reading across to a long-form hit on the same subject.
    """
    if not want:
        return outliers
    on = [v for v in outliers if v.get("format") == want]
    off = [v for v in outliers if v.get("format") != want]
    print(f"[research] {len(on)} {want}-format outliers, {len(off)} other")
    if len(on) < MIN_PREFERRED:
        print(f"[research] fewer than {MIN_PREFERRED} {want} outliers, "
              "keeping the rest as backup")
    return (on + off)[:max(limit, len(on))]


def find_topics(api_key, cfg):
    """Return candidate topics, strongest signal first.

    Each item is {title, channel, views, format, multiple}. `multiple` is
    None for the trending fallback, where there is no per-channel baseline.
    """
    handles = [h for h in (cfg.get("channels") or []) if h and "REPLACE" not in h]

    if handles:
        channel_ids = _resolve_handles(api_key, handles)
        source = f"{len(channel_ids)} configured channel(s)"
    else:
        # No curated list yet: measure the channels currently trending in
        # this category. Their topics are at least in the right neighbourhood.
        trending = _trending(api_key, cfg)
        channel_ids = list(dict.fromkeys(
            v["snippet"]["channelId"] for v in trending
        ))[:cfg["seed_channels"]]
        source = f"{len(channel_ids)} channel(s) seeded from the {cfg['region']} trending chart"

    print(f"[research] measuring {source}")

    outliers = []
    for channel_id, (name, playlist) in _uploads_playlists(api_key, channel_ids).items():
        try:
            uploads = _recent_uploads(api_key, playlist, cfg["last_n"])
        except RuntimeError as exc:
            # One unreadable channel should not end the run.
            print(f"[research] skipped {name}: {exc}")
            continue
        hits = _outliers_for_channel(uploads, cfg)
        print(f"[research] {name}: {len(uploads)} uploads, {len(hits)} outlier(s)")
        outliers.extend(hits)

    if outliers:
        outliers.sort(key=lambda v: v["multiple"], reverse=True)
        outliers = _prefer_format(outliers, cfg.get("prefer_format"),
                                  cfg["limit"])
        return _shortlist(outliers, cfg["limit"])

    # Nothing cleared the bar -- rather than lose the day, fall back to the
    # plain trending chart with no baseline attached.
    print(f"[research] no outliers at {cfg['multiple']}x, falling back to trending titles")
    return [{
        "title": v["snippet"]["title"],
        "channel": v["snippet"]["channelTitle"],
        "views": int(v["statistics"].get("viewCount", 0)),
        "format": "long",
        "multiple": None,
    } for v in _trending(api_key, cfg)][:cfg["limit"]]


if __name__ == "__main__":
    # `python src/research.py` -- show what today's topics would be, without
    # rendering or uploading anything. Use it to tune `multiple` and to try
    # out channel handles before committing them to config.yaml.
    import os
    import pathlib

    import yaml

    root = pathlib.Path(__file__).resolve().parent.parent
    settings = yaml.safe_load((root / "config.yaml").read_text())["research"]

    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        raise SystemExit("set YOUTUBE_API_KEY first")

    print()
    for i, item in enumerate(find_topics(key, settings), 1):
        score = f"{item['multiple']}x" if item["multiple"] else "trending"
        print(f"{i:2}. {score:>9}  {item['views']:>10,}  "
              f"[{item['format']:<5}] {item['channel']}: {item['title'][:60]}")
