"""One run = one long-form video plus its Shorts cuts."""

import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

import beats
import demand
import episodes as top_eps
import animate
import footage
import images
import kaggle_clips
import official_images
import render
import research
import script_gen
import speech
import upload as yt
import visuals
import voice

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
STATE = ROOT / "state" / "published.json"

# Used when the model's own visual_query matches nothing on Openverse.
FALLBACK_QUERY = "abstract technology background"


def need(name):
    value = os.environ.get(name)
    if not value:
        sys.exit(f"missing required secret: {name}")
    return value


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"topics": [], "videos": []}


# Rejections that mean a rights problem rather than a bad file.
RIGHTS_REJECTIONS = {
    "copyright", "claim", "legal", "trademark", "termsOfUse", "inappropriate",
}

# Per-credit cap. Truncating the block as a whole would silently drop whole
# attributions, and a CC-BY image with no credit is a licence breach, so
# every image keeps a line even if the line itself is shortened.
CREDIT_CHARS = 110


def _weighted(niches):
    """A rotation in which `weight: 2` gives a niche two turns a cycle,
    interleaved so it never runs twice in a row; `weight: 0` drops it."""
    rounds = max(n.get("weight", 1) for n in niches)
    return [n for r in range(rounds) for n in niches if n.get("weight", 1) > r]


def _todays_niche(cfg, state):
    """Pick this run's niche, cycling through the configured list.

    Rotating on the number of videos already published rather than the
    date keeps the cycle even when a run is skipped or fails.
    """
    niches = cfg.get("niches") or []
    if not niches:
        # No list configured: behave exactly as before, one implicit niche.
        return {"name": "default", "category_id": cfg["research"]["category_id"],
                "channels": cfg["research"].get("channels") or [],
                "searches": []}
    # The monthly animated Short has its own niche and must not take a
    # turn: counting it would silently skip one strand every month.
    regular = [v for v in state["videos"]
               if not v.get("animated") and v.get("format") != "weekly"]
    return _weighted(niches)[len(regular) % len(_weighted(niches))]


def _narrate(scenes, cfg, azure, voice_name=None):
    """Narrate every scene, with one engine for the whole run.

    Engines must not be mixed. Azure returns 24kHz and Piper 22.05kHz, and
    the concat demuxer stream-copies, so a run that switched halfway would
    produce a video whose audio turns to noise at that point. Azure is
    tried for all scenes; any failure restarts the pass on Piper.
    """
    speech_cfg = dict(azure.get("speech") or {})
    key = os.environ.get("AZURE_SPEECH_KEY")
    # A niche in another language brings its own voice. Piper's voice is
    # English, so there is no fallback for it: a lost day beats a Short
    # of Hindi read in an English accent.
    if voice_name:
        speech_cfg["voice"] = voice_name

    if key and speech_cfg.get("voice"):
        try:
            for i, scene in enumerate(scenes):
                wav = BUILD / f"scene{i:02d}.wav"
                scene["duration"] = speech.synth(
                    key, speech_cfg["region"], speech_cfg["voice"],
                    scene["narration"], wav, speech_cfg.get("rate", "0%"),
                )
                scene["wav"] = wav
            print(f"[voice] azure {speech_cfg['voice']}")
            return
        except Exception as exc:
            if voice_name:
                sys.exit(f"[voice] azure {voice_name} failed ({exc}); no fallback voice")
            print(f"[voice] azure failed ({exc}); re-narrating with piper")
    if voice_name:
        sys.exit(f"[voice] {voice_name} needs AZURE_SPEECH_KEY; no fallback voice")

    model = voice.ensure_voice(cfg["voice"]["name"], ROOT / "voices")
    for i, scene in enumerate(scenes):
        wav = BUILD / f"scene{i:02d}.wav"
        scene["duration"] = voice.synth(
            model, scene["narration"], wav, cfg["voice"]["length_scale"]
        )
        scene["wav"] = wav
    print(f"[voice] piper {cfg['voice']['name']}")


# Framing hints, cycled when a scene gets several pictures. Without them
# the same prompt three times returns three near-identical frames, which
# defeats the point of cutting more often.
SHOTS = ("wide establishing shot", "medium shot", "close-up detail")


def _official(niche, scenes, build, per, agent, video=False):
    """The series' own anime and manga images for every scene, or {}.

    By request, anime videos show the real characters rather than
    generated look-alikes. An animated video uses them as each clip's
    first frame (`video`: anime screenshots first, since a colour frame
    animates better than a manga panel). Each scene names its character; a character's
    pictures are fetched once and dealt out across their scenes without
    repeats. All-or-nothing: if any scene comes up empty, the caller
    generates the whole video instead, so one video never mixes the two.
    """
    wiki = (niche.get("wikis") or {}).get(niche.get("show") or "")
    if not (niche.get("official_images") and wiki):
        return {}
    pool, out = {}, {}
    for i, scene in enumerate(scenes):
        who = (scene.get("character") or "").strip()
        if not who:
            return {}
        if who not in pool:
            pool[who] = official_images.find(niche["show"], who, agent,
                                             want=12, override=wiki)
            if video:
                pool[who].sort(key=lambda f: f["kind"] != "anime")
        paths = []
        while pool[who] and len(paths) < per:
            image = pool[who].pop(0)
            path = build / f"off{i:02d}_{len(paths)}.img"
            try:
                official_images.download(image["url"], path, agent)
            except Exception as exc:
                print(f"[official] {image['title']}: {str(exc)[:80]}")
                continue
            paths.append((path, image))
        if not paths:
            print(f"[official] no images for {who!r} -- generating instead")
            return {}
        out[i] = paths
    return out


def _scene_image(i, scene, out, vid, azure, image_api, used_ids, shot=None):
    """One scene's picture: generated if Azure is configured, else stock.

    Falling back per scene rather than per run is deliberate here, unlike
    narration. Azure's content filter rejects individual prompts -- combat,
    weapons, named characters -- and one rejected scene should cost one
    stock photo, not the whole video's look.
    """
    if image_api:
        cfg = azure["openai"]
        # The framing hint helps a generator and hurts a stock search, so
        # it is added here and not to the fallback query below.
        query = scene["visual_query"]
        if shot is not None:
            query = f"{query}, {SHOTS[shot % len(SHOTS)]}"
        try:
            return images.generate(
                image_api, cfg["image_deployment"], query,
                out, vid["orientation"], cfg.get("image_quality", "medium"),
                cfg.get("image_style", ""), rpm=cfg.get("image_rpm", 2),
            )
        except Exception as exc:
            print(f"[scene {i:02d}] generation failed ({str(exc)[:120]})")

    for query in (scene["visual_query"], FALLBACK_QUERY):
        try:
            return visuals.fetch_image(query, out, vid["orientation"], used_ids)
        except LookupError as exc:
            print(f"[scene {i:02d}] {exc}")
    return None


def _thumbnail_source(script, scenes, azure, image_api, vid):
    """A picture composed for a feed tile, not a frame borrowed from one.

    Thumbnails are the only lever that decides whether anything else in
    the video matters, and a scene still is composed for a 1920px frame,
    not for a 320px tile with text across the bottom third. A dedicated
    generation costs about a paisa.
    """
    cfg = azure.get("openai") or {}
    if image_api and script.get("thumbnail_visual"):
        out = BUILD / "thumb_src.img"
        try:
            images.generate(
                image_api, cfg["image_deployment"], script["thumbnail_visual"],
                out, "landscape", cfg.get("image_quality", "medium"),
                cfg.get("thumbnail_style", ""), rpm=cfg.get("image_rpm", 2),
            )
            return out
        except Exception as exc:
            print(f"[thumb] generation failed ({str(exc)[:120]})")
    # Whatever the video actually opens with, photo or footage.
    opener = BUILD / "thumb_frame.png"
    render.frame(scenes[0]["clips"][0], opener)
    return opener


def _set_short_thumbnail(youtube, video_id, text, clip, channel):
    """A vertical cover for a Short, from a frame of its own video.

    Shorts take custom thumbnails since November 2026; they show on the
    home page, the channel's Shorts tab and search, not in the swipe feed.
    A frame of the video itself, so the cover never promises a picture the
    Short does not have. Never fatal, like _set_thumbnail.
    """
    try:
        still = BUILD / f"cover_{video_id}.png"
        render.frame(clip, still, at=min(2.5, render._duration(clip) / 2))
        cover = BUILD / f"cover_{video_id}.jpg"
        render.thumbnail(still, cover, text, channel, BUILD, vertical=True)
        if not yt.wait_processed(youtube, video_id):
            print("[thumb] still processing after 15 min, skipped")
            return
        yt.set_thumbnail(youtube, video_id, cover)
        print(f"[thumb] short cover set {text!r}")
    except Exception as exc:
        print(f"[thumb] short cover skipped: {exc}")


def _set_thumbnail(youtube, video_id, script, still, brand):
    """Build a thumbnail from the opening still and attach it.

    Never fatal. By the time this runs the video is already live, and the
    two ways it can fail are both survivable: ffmpeg's drawtext needs a
    font fontconfig can resolve, and thumbnails.set needs a phone-verified
    channel. Either way YouTube keeps its auto-picked frame.
    """
    # The model is asked for thumbnail_text but does not always return it.
    text = script.get("thumbnail_text") or " ".join(script["title"].split()[:4])
    path = BUILD / "thumb.jpg"
    try:
        render.thumbnail(still, path, text, brand.get("channel_name", ""), BUILD)
        yt.set_thumbnail(youtube, video_id, path)
        print(f"[thumb] set {text!r}")
    except Exception as exc:
        print(f"[thumb] skipped: {exc}")


def _disclosure(pictures):
    """Say so when the imagery was generated.

    YouTube requires disclosure of synthetic content that could be mistaken
    for real. Illustrated b-roll is a soft case, but a line in the
    description costs nothing and settles it.
    """
    if not any(p.get("generated") for p in pictures):
        return ""
    return "\n\nImagery in this video is AI-generated."


def _credits_block(images):
    """Attribution for anything in the video that someone else made.

    Covers Openverse stills and stock footage; generated imagery carries
    an empty credit and is skipped, since no third party holds rights in
    it. YouTube cuts descriptions at 5000 characters and upload.py trims
    to 4900, so each credit is shortened individually rather than the
    list being cut short -- dropping a CC-BY attribution would be a
    licence breach.
    """
    seen, lines = set(), []
    for image in images:
        credit = (image.get("credit") or "").strip()
        if not credit or credit in seen:
            continue
        seen.add(credit)
        if len(credit) > CREDIT_CHARS:
            credit = credit[:CREDIT_CHARS - 1].rstrip() + "…"
        lines.append(f"- {credit}")

    if not lines:
        return ""
    return "\n\nVisual credits:\n" + "\n".join(lines)


# YouTube only renders a chapter list if the first entry is at 0:00,
# there are at least three, and each runs 10 seconds or more. Break any
# one of those and it silently shows nothing, so the list is emitted only
# when all three hold.
MIN_CHAPTERS = 3
MIN_CHAPTER_SECONDS = 10


def _stamp(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _chapters(segments, scenes):
    """A skippable chapter list, or "" when the rules cannot be met.

    `segments` carries each scene's real start time, already offset by
    the intro card, so the stamps match the rendered video rather than
    the sum of narration lengths.
    """
    labels = [(scene.get("chapter") or "").strip() for scene in scenes]
    if len(segments) != len(labels) or not all(labels):
        return ""

    # The first chapter must be 0:00, and scene 1 starts after the intro
    # card. Giving the card a chapter of its own does not work: it runs
    # 2.5 seconds, under the 10-second floor, which would void the whole
    # list. So scene 1's chapter opens at 0:00 and absorbs the card.
    rows = [(start, label) for (_, start, _), label in zip(segments, labels)]
    rows[0] = (0.0, rows[0][1])

    if len(rows) < MIN_CHAPTERS:
        return ""
    gaps = [b[0] - a[0] for a, b in zip(rows, rows[1:])]
    if any(g < MIN_CHAPTER_SECONDS for g in gaps):
        return ""

    # The heading travels with the list, so a suppressed list cannot
    # leave an empty "Chapters" heading stranded in the template.
    return "Chapters\n" + "\n".join(
        f"{_stamp(start)} {label}" for start, label in rows)


# YouTube shows the first three hashtags above the title and ignores
# EVERY hashtag in a description that carries more than fifteen, so the
# cap is a real limit rather than a style choice.
HASHTAG_LIMIT = 12


def _hashtags(tags, limit=HASHTAG_LIMIT):
    """Tags as hashtags, most specific first.

    The first three are the ones shown above the title, so the model is
    asked for specific tags before generic ones and that order is kept.
    """
    out = []
    for tag in tags[:limit]:
        word = "".join(c for c in tag.title() if c.isalnum())
        if word:
            out.append(f"#{word}")
    return " ".join(out)


def _animate_all(scenes, anim_cfg, build_dir, style="", frames=None):
    """Every animated clip for the run, as {scene index: (path, source)}.

    Batched rather than generated inside the scene loop because Kaggle
    is a batch machine: it boots, downloads ten gigabytes of weights and
    then runs, so one kernel per clip would pay that setup every time.
    Replicate is per-call and does not need this, but running both the
    same way keeps one shape in the scene loop instead of two.

    A short return is normal. A clip that fails is simply absent, and
    the caller falls back to a generated still for that scene.

    `frames`, one base64 JPEG per scene (render.first_frame), makes
    Kaggle animate each clip from that picture instead of from text alone.
    """
    provider = (anim_cfg.get("provider") or "replicate").lower()
    # A video model draws what it is told, in whatever look it defaults
    # to -- photo-real, for this one. An anime strand's clips need the
    # look asked for explicitly, the way an image strand has image_style.
    quality = ((anim_cfg.get("kaggle") or {}).get("quality") or "").strip()
    prompts = [", ".join(p for p in (style, s["visual_query"], quality) if p)
               for s in scenes]

    if provider == "kaggle":
        kag = anim_cfg.get("kaggle") or {}
        if not kag.get("owner"):
            sys.exit("animate.kaggle.owner is empty -- set it to your "
                     "Kaggle account name (kaggle.com/settings)")
        if not kaggle_clips.available():
            sys.exit("the kaggle CLI is not installed -- `pip install kaggle`")
        clips = kaggle_clips.generate(
            {"model_id": kag["model_id"], "prompts": prompts,
             "width": int(kag["width"]), "height": int(kag["height"]),
             "seconds": int(anim_cfg.get("seconds", 5)),
             "fps": int(kag["fps"]), "steps": int(kag["steps"]),
             "guidance": float(kag.get("guidance", 5.0)),
             **({"frames": frames} if frames else {})},
            kag["owner"], kag["slug"], build_dir / "kaggle",
            build_dir / "kernel", kag.get("machine", "NvidiaTeslaT4"),
            int(kag.get("timeout_minutes", 120)),
        )
        return {i: (path, {"id": f"kaggle:{kag['slug']}:{i}", "credit": "",
                           "licence": "generated", "source": "",
                           "query": prompts[i], "generated": True,
                           "animated": True})
                for i, path in clips.items()}

    rep = anim_cfg.get("replicate") or {}
    animate.reset_budget()
    out = {}
    for i, prompt in enumerate(prompts):
        src = build_dir / f"anim{i:02d}.mp4"
        try:
            # The only path in this project that spends money, so there
            # is no silent retry: a failure drops to a free still rather
            # than billing again.
            out[i] = (src, animate.clip(
                need("REPLICATE_API_TOKEN"), rep["model"], prompt, src,
                seconds=int(anim_cfg.get("seconds", 5)),
                resolution=rep.get("resolution", "720p"),
                aspect_ratio=rep.get("aspect_ratio", "9:16"),
            ))
        except Exception as exc:
            print(f"[animate] clip {i} failed: {str(exc)[:160]}")
    return out


def _join(clips, out, animated, anim_cfg):
    """Animated videos get transitions between clips (anim_cfg
    `transitions`); everything else is a plain stream-copy concat."""
    kinds = anim_cfg.get("transitions") or []
    if animated and kinds and len(clips) > 1:
        render.xfade_concat(clips, out, kinds,
                            float(anim_cfg.get("transition_seconds", 0.35)))
    else:
        render.concat(clips, out, BUILD, "v")


def _reel_track(reel_cfg, state, contact="", done=None):
    """This reel's music: the next track in rotation, downloaded.

    Fetched before the Kaggle job starts, so a bad URL fails in seconds
    rather than after an hour of GPU time.
    """
    tracks = reel_cfg.get("tracks") or []
    if not tracks:
        sys.exit("animate.reel.tracks is empty -- a reel has no music")
    if done is None:
        done = sum(1 for v in state["videos"] if v.get("format") == "reel")
    track = tracks[done % len(tracks)]
    url = f"{reel_cfg['source'].rstrip('/')}/{track['file']}"
    agent = "yt-autopilot/1.0" + (f" (+{contact})" if contact else "")
    response = requests.get(url, headers={"User-Agent": agent}, timeout=120)
    response.raise_for_status()
    path = BUILD / "music.mp3"
    path.write_bytes(response.content)
    return track, path


def _publish_at(position, hours, privacy):
    """When the Short at `position` in this run should go live, or None.

    A Short is seeded to a small test audience and grows only if that
    audience watches it, so publishing a run's Shorts in the same minute
    puts them in front of the same people and makes them compete. The
    first goes out now; the rest are spaced `hours` apart.

    Returns None for the first Short, and for any privacy other than
    public -- YouTube only schedules a private video, so asking for a
    publish time on an already-private upload would be a no-op that
    silently changed what "unlisted" meant.
    """
    if not position or not hours or privacy != "public":
        return None
    when = datetime.now(timezone.utc) + timedelta(hours=hours * position)
    return when.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _describe(script, scenes, segments, used, cfg):
    """Assemble the video description from the configured template."""
    parts = {
        "description": script["description"].strip(),
        "chapters": _chapters(segments, scenes),
        "hashtags": _hashtags(script.get("tags") or []),
        # Still available as a placeholder, but no longer in the shipped
        # template. YouTube's own altered-content toggle in Studio is the
        # mechanism it actually reads; a line of description text was
        # never what satisfied it.
        "disclosure": _disclosure(used).strip(),
        "credits": _credits_block(used).strip(),
    }
    template = (cfg["upload"].get("description_template") or "").strip()
    if not template:
        # No template configured: the original layout, unchanged.
        return (script["description"] + cfg["upload"].get("footer", "")
                + _disclosure(used) + _credits_block(used))

    text = template.format(**parts)
    # A blank placeholder leaves its own blank line behind; collapse runs
    # of them so an absent section does not open a hole in the layout.
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _recent_titles(state):
    """Titles actually published, newest last.

    In shorts mode the titles viewers see are the per-scene ones, not
    the run's working label, so both are collected -- otherwise the
    anti-repetition feedback would be looking at the wrong strings.
    """
    out = []
    for video in state.get("videos", []):
        out.extend(t for t in (video.get("titles") or []) if t)
        if not video.get("titles") and video.get("title"):
            out.append(video["title"])
    return out


def _report_rejections(youtube, state):
    """Flag anything YouTube rejected since the last run.

    Only rejections are visible here. A Content ID claim on a video that is
    live and playing does not appear in the Data API at all, so that still
    needs a look in YouTube Studio.
    """
    recent = []
    for video in state["videos"][-5:]:
        recent.append(video.get("long"))
        recent.extend(video.get("shorts") or [])
    recent = [v for v in recent if v]
    if not recent:
        return []

    try:
        found = yt.statuses(youtube, recent)
    except Exception as exc:                        # never block a run on this
        print(f"[check] could not read earlier video status: {exc}")
        return []

    problems = []
    for video_id, status in found.items():
        reason = status.get("rejection") or status.get("failure")
        if status.get("upload") not in ("rejected", "failed") and not reason:
            continue
        label = "RIGHTS" if reason in RIGHTS_REJECTIONS else "REJECTED"
        print(f"[check] {label}: https://youtu.be/{video_id} -- {reason or status.get('upload')}")
        problems.append({"video": video_id, "reason": reason,
                         "upload": status.get("upload")})

    if problems:
        print(f"[check] {len(problems)} earlier upload(s) need attention in "
              f"YouTube Studio -- see state/published.json")
    return problems


def _write_script(cfg, azure, prompt):
    """The script from Azure when configured, else Gemini's free tier."""
    az_endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT")
    az_key = os.environ.get("AZURE_OPENAI_KEY")
    if az_endpoint and az_key and (azure.get("openai") or {}).get("chat_deployment"):
        try:
            script = script_gen.generate_azure(
                az_endpoint, az_key, azure["openai"]["chat_deployment"], prompt
            )
            print(f"[script] azure {azure['openai']['chat_deployment']}")
            return script
        except Exception as exc:
            print(f"[script] azure failed ({str(exc)[:160]}); falling back to gemini")
    return script_gen.generate(
        need("GEMINI_API_KEY"), cfg["script"]["model"], prompt,
        cfg["script"].get("fallback_models") or (),
    )


def main():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    state = load_state()
    BUILD.mkdir(exist_ok=True)

    # 1. Which niche is this run's, what over-performed in it, and what
    #    are people searching for there?
    niche = _todays_niche(cfg, state)
    # Decided here, before the script is written, because how a scene's
    # "visual_query" should be phrased depends on whether it will be
    # searched for in an archive or handed to an illustrator.
    use_footage = bool(niche.get("footage", (cfg["video"]).get("footage", True)))
    # "shorts": every scene is its own standalone video and no long-form
    # is built. Decided here because the script has to be written as
    # independent pieces rather than one narrative cut up afterwards.
    # YT_MODE lets the monthly workflow ask for an animated run without
    # committing the daily one to it -- config.yaml stays on "shorts",
    # so a mistake in the schedule cannot start billing a card.
    mode = (os.environ.get("YT_MODE")
            or cfg["video"].get("mode") or "long").lower()
    shorts_only = mode == "shorts"
    # "animated" is also a Short, but one vertical video built from a few
    # generated clips rather than several standalone ones. Structurally
    # that is the long-form path -- scenes concatenated into one video --
    # just at Shorts dimensions with no title cards.
    animated = mode == "animated"
    # "mix": one vertical Short covering several different items, over
    # generated stills. The regular Mon/Wed/Fri format.
    mix = mode == "mix"
    # The animated Short has its own subject -- cute, moving things -- and
    # does not take a turn from the regular rotation. Footage is never
    # used on it, whatever the rotation's niche says.
    anim_niches = (cfg.get("animate") or {}).get("niches") or []
    if animated and anim_niches:
        # Its own rotation, counted on animated posts only. `weight: 2`
        # gives a niche two turns a cycle, interleaved so it never runs
        # twice in a row; `weight: 0` drops it.
        rotation = _weighted(anim_niches)
        done = sum(1 for v in state["videos"] if v.get("animated"))
        niche = rotation[done % len(rotation)]
        # A manual run can name its niche (animate.yml's `niche` input).
        forced = os.environ.get("YT_NICHE", "").strip()
        if forced:
            niche = next((n for n in anim_niches if n["name"] == forced), None)
            if niche is None:
                sys.exit(f"YT_NICHE={forced!r} is not in animate.niches")
        use_footage = False
    # A reel is an animated run with music in place of narration; which
    # animated runs are reels is set per entry in animate.niches.
    reel = animated and niche.get("format") == "reel"
    # A "who would win" fight between two characters from different series.
    versus = animated and niche.get("format") == "versus"
    # Every format except the legacy two builds ONE vertical Short by
    # concatenating its scenes.
    single = animated or mix
    print(f"[niche] {niche['name']}  "
          f"({'footage' if use_footage else 'illustrated'}, "
          f"{mode})")

    search = {**cfg["research"], **niche}
    # Making Shorts means wanting to know what works AS a Short. Those
    # outliers behave differently from long-form hits, and the research
    # step already buckets the two separately to get its baselines right.
    if (shorts_only or single) and not search.get("prefer_format"):
        search["prefer_format"] = "short"
    candidates = research.find_topics(need("YOUTUBE_API_KEY"), search)
    if not candidates:
        sys.exit("research returned nothing -- check region/category and the API key")
    for c in candidates[:5]:
        ratio = f"{c['multiple']}x normal" if c["multiple"] else "trending"
        print(f"[research] {ratio:>12}  {c['title'][:70]!r}")

    # Trending says what is being watched; autocomplete says what is being
    # looked for. The second is the one with unmet demand in it.
    # The niche's region, not the global one: a Bollywood strand reads
    # India's chart, and what Americans type into search says nothing
    # about what Indian viewers are looking for.
    searched = demand.searched_for(niche.get("searches") or [], search["region"])

    # A niche with a `shows` list works through it in order, one series
    # per video, counted across every niche and post that uses the list so
    # the same series never runs twice in a row. Every 5th video is a free
    # pick of some other popular series: the list has priority, not a
    # monopoly.
    if niche.get("shows"):
        # Shared by every niche on the list (anime and the reel), so a
        # reel never repeats the series the last anime video covered.
        k = sum(1 for v in state["videos"] if "series" in v)
        shows = niche["shows"]
        show = None if (k + 1) % 5 == 0 else shows[(k - k // 5) % len(shows)]
        niche = {**niche, "show": show}
        print(f"[niche] series: {show or 'free pick outside the list'}")

    # Best-rated episodes of popular anime, for a niche that asks. Keys
    # already used are passed in so the same favourite is not picked
    # every run -- that list barely moves week to week.
    best = []
    if niche.get("episodes"):
        covered = [k for v in state["videos"]
                   for k in (v.get("episodes") or [v.get("episode")]) if k]
        best = top_eps.top_episodes(covered=covered, title=niche.get("show"))
        for e in best[:3]:
            print(f"[episodes] {e['score']:.2f}  {e['anime']} ep {e['episode']}")

    anim_cfg = cfg.get("animate") or {}
    # An animated run writes one scene per clip, and clips are what is
    # being paid for -- so the shot count comes from the animate block,
    # not from script.scenes. Without this the model wrote twelve scenes
    # against a three-clip budget and nine of them came out as stills.
    reel_cfg = anim_cfg.get("reel") or {}
    scene_count = (int(reel_cfg.get("clips", 6)) if reel
                   else int(anim_cfg.get("clips", 3)) if animated
                   else int(cfg["script"].get("mix_items", 3)) if mix
                   else cfg["script"]["scenes"])
    prompt = script_gen.build_prompt(
        candidates, state["topics"][-40:],
        scene_count, cfg["script"]["shorts"], searched,
        niche=niche, illustrated=not use_footage, shorts_only=shorts_only,
        recent_titles=_recent_titles(state), animated=animated,
        clip_seconds=int(anim_cfg.get("seconds", 5)),
        timely=bool(niche.get("timely")), episodes=best,
        mix=mix, reel=reel, versus=versus,
    )

    azure = cfg.get("azure") or {}
    # A niche may dress its scenes differently -- cel-shaded for anime,
    # neon for gaming -- so the strands are told apart at a glance. The
    # thumbnail style stays global on purpose: a thumbnail has to be bold
    # and legible at postage-stamp size whatever it is about.
    if niche.get("image_style"):
        azure = {**azure, "openai": {**(azure.get("openai") or {}),
                                     "image_style": niche["image_style"]}}
    az_endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT")
    az_key = os.environ.get("AZURE_OPENAI_KEY")

    script = _write_script(cfg, azure, prompt)
    scenes = script["scenes"]
    if shorts_only:
        # Each scene is an upload here; a model that writes one extra
        # must not post one extra.
        scenes = scenes[:cfg["script"]["shorts"]]
    print(f"[script] {script['title']!r} -- {len(scenes)} scenes")

    # 2. Narration for the whole run, then imagery scene by scene.
    vid = cfg["video"]
    anim_clips, official = {}, {}
    clip_seconds = float(anim_cfg.get("seconds", 5))
    if mix:
        # A regular mix is a single vertical Short of stills, one item
        # per scene, with a cut partway through each item.
        vid = {**vid, "width": cfg["shorts"]["width"],
               "height": cfg["shorts"]["height"],
               "orientation": "portrait",
               "images_per_scene": int(cfg["script"].get("mix_images", 2))}
    # A quiet CC0 music bed under narrated animated videos. Optional: a
    # failed download costs the music, never the video.
    bed = None
    if animated and not reel and anim_cfg.get("music_bed"):
        try:
            bed = _reel_track(
                reel_cfg, state, (cfg.get("footage") or {}).get("contact", ""),
                done=sum(1 for v in state["videos"] if v.get("animated")))
            print(f"[music] bed: {bed[0]['title']}")
        except Exception as exc:
            print(f"[music] bed skipped: {str(exc)[:120]}")
    if reel:
        track, music = _reel_track(reel_cfg, state,
                                   (cfg.get("footage") or {}).get("contact", ""))
        beat_start, period = beats.analyse(music)
        cut = beats.cut_length(period, clip_seconds)
        print(f"[reel] {track['title']}: {60 / period:.0f} bpm, "
              f"{cut:.2f}s cuts from {beat_start:.2f}s")
    if animated:
        # A Short, so vertical -- and built from clips, so there are no
        # Ken Burns dimensions to match and one shot per scene.
        vid = {**vid, "width": cfg["shorts"]["width"],
               "height": cfg["shorts"]["height"],
               "orientation": "portrait", "images_per_scene": 1,
               "footage": False}
        provider = (anim_cfg.get("provider") or "replicate").lower()
        print(f"[animate] {len(scenes)} clips x "
              f"{anim_cfg.get('seconds', 5)}s via {provider}")
        if provider == "replicate":
            # Kaggle is free and capped by its own weekly GPU budget;
            # this cap exists because Replicate bills per second and a
            # runaway loop there costs money rather than time.
            cost = animate.estimate_cost(
                len(scenes), int(anim_cfg.get("seconds", 5)),
                float((anim_cfg.get("replicate") or {})
                      .get("rate_per_second", 0.07)))
            print(f"[animate] about ${cost:.2f} this run")
            if len(scenes) > animate.MAX_CLIPS_PER_RUN:
                sys.exit(f"{len(scenes)} clips exceeds the "
                         f"{animate.MAX_CLIPS_PER_RUN}-clip safety cap")
        # A niche can override Kaggle settings -- the reel renders smaller
        # because six clips at full size would not fit the run's time.
        if niche.get("kaggle"):
            anim_cfg = {**anim_cfg, "kaggle": {**(anim_cfg.get("kaggle") or {}),
                                               **niche["kaggle"]}}
        style = (niche.get("clip_style") or "").strip()
        # A real-character video about a known series asks for that
        # series' own look, so a clip reads as a frame of the episode
        # rather than generic anime.
        if niche.get("characters") and niche.get("show"):
            style = (f"official {niche['show']} TV anime art style, frame from "
                     f"the original anime episode, {style}")
        # By request, a real video rather than stills: the series' own
        # screenshot of the character is each clip's first frame, and the
        # model animates it from there. A clip that fails falls back to
        # that same picture with camera motion.
        official = _official(niche, scenes, BUILD, 1, official_images.AGENT,
                             video=True)
        frames = None
        if official:
            kag = anim_cfg.get("kaggle") or {}
            frames = [render.first_frame(official[i][0][0], BUILD / f"first{i:02d}.jpg",
                                         int(kag["width"]), int(kag["height"]))
                      for i in range(len(scenes))]
            print(f"[official] {len(frames)} clips start from official images")
        anim_clips = _animate_all(scenes, anim_cfg, BUILD, style=style,
                                  frames=frames)
    if reel:
        # No voice: every scene is one beat-aligned cut. Boundaries are
        # snapped to the frame grid, so per-clip rounding cannot add up
        # to drift across the reel.
        fps = vid["fps"]
        edges = [round(k * cut * fps) / fps for k in range(len(scenes) + 1)]
        for k, scene in enumerate(scenes):
            scene["duration"] = edges[k + 1] - edges[k]
            scene["wav"] = None
    else:
        _narrate(scenes, cfg, azure, niche.get("voice"))

    image_api = None
    if az_endpoint and az_key and (azure.get("openai") or {}).get("image_deployment"):
        image_api = images.client(az_endpoint, az_key)

    # Commons needs no key, so footage is attempted whenever it is switched
    # on -- the Pexels and Pixabay keys only add providers on top.
    #
    # Whether this niche uses footage at all was settled before the
    # script was written; see the note there.
    footage_keys = {}
    if use_footage:
        # Wikimedia refuses anonymous automated downloads; see footage.CONTACT.
        footage.CONTACT = (cfg.get("footage") or {}).get("contact", "")
        footage_keys = {k: v for k, v in (
            ("pexels", os.environ.get("PEXELS_API_KEY")),
            ("pixabay", os.environ.get("PIXABAY_API_KEY")),
        ) if v}
        available = list(footage_keys)
        if footage.CONTACT:
            available.append("commons")
        else:
            print("[footage] footage.contact is empty in config.yaml, so "
                  "Wikimedia will refuse every download")
        print(f"[footage] providers: {', '.join(available) or 'none'}")
        if not available:
            use_footage = False
    if not use_footage:
        print("[footage] off -- every shot is a generated still")

    # One still held for 25 seconds reads as a slideshow however good the
    # picture is. Cutting every 8 or so seconds is what holds attention.
    per_scene = max(1, int(vid.get("images_per_scene", 1)))
    if not animated:
        official = _official(niche, scenes, BUILD, per_scene,
                             official_images.AGENT)

    used_images, used = set(), []
    for i, scene in enumerate(scenes):
        scene["sources"], scene["clips"] = [], []
        span = scene["duration"] / per_scene

        for k in range(per_scene):
            # Cycle motions across the whole video, not within each scene,
            # so two neighbouring still clips never move the same way.
            shot_no = i * per_scene + k
            clip = BUILD / f"clip{i:02d}_{k}.mp4"

            picture = None
            if animated and i in anim_clips:
                # Already generated in one batch before this loop; a
                # scene missing from it failed there and falls through
                # to a still, which is free.
                src, picture = anim_clips[i]
                render.video_clip(src, clip, span,
                                  vid["width"], vid["height"], vid["fps"],
                                  stretch_from=clip_seconds)
                if i in official:
                    picture = {**picture, "credit": f"{niche['show']} official "
                               f"artwork via {niche['wikis'][niche['show']]}.fandom.com"}
                print(f"[scene {i:02d}] animated clip")
            elif i in official:
                src, image = official[i][k % len(official[i])]
                render.poster_clip(src, clip, span,
                                   vid["width"], vid["height"], vid["fps"],
                                   motion=shot_no)
                wiki = niche["wikis"][niche["show"]]
                picture = {"id": f"official:{image['url']}", "poster": True,
                           "credit": f"{niche['show']} official artwork via "
                                     f"{wiki}.fandom.com"}
                print(f"[scene {i:02d}] official {image['kind']}: {image['title']}")

            # Real footage next: it moves. A generated still is on-topic
            # but static, so it is the fallback rather than the default.
            if picture is None and use_footage:
                src = BUILD / f"foot{i:02d}_{k}.mp4"
                try:
                    picture = footage.fetch_clip(
                        footage_keys, scene["visual_query"], src,
                        vid["orientation"], used_images,
                        width=vid["width"], height=vid["height"],
                    )
                    render.video_clip(src, clip, span,
                                      vid["width"], vid["height"], vid["fps"])
                except LookupError as exc:
                    print(f"[scene {i:02d}] {exc}")
                    picture = None

            if picture is None:
                src = BUILD / f"still{i:02d}_{k}.img"
                picture = _scene_image(
                    i, scene, src, vid, azure, image_api, used_images,
                    shot=k if per_scene > 1 else None,
                )
                if picture is None:
                    sys.exit(f"scene {i}: no imagery, even for the fallback query")
                render.still_clip(src, clip, span,
                                  vid["width"], vid["height"], vid["fps"],
                                  motion=shot_no)

            used_images.add(picture["id"])
            used.append(picture)
            scene["sources"].append({"path": src, "footage": bool(picture.get("footage")),
                                     "poster": bool(picture.get("poster"))})
            scene["clips"].append(clip)

        shots = used[-per_scene:]
        moving = sum(1 for p in shots if p.get("footage"))
        print(f"[scene {i:02d}] {scene['duration']:5.1f}s  {per_scene} shot(s), "
              f"{moving} footage  {scene['visual_query']}")

    # 3. Long-form: cards, concat, burn captions, attach narration.
    #    Skipped wholesale in shorts mode -- no cards, no concat, no
    #    thumbnail. A Short is not a clip of something longer here; each
    #    one is the whole video.
    # No title card on an animated Short: it is 25 seconds long and the
    # first of them decides whether anyone watches the rest.
    brand = {} if single else (cfg.get("branding") or {})
    long_id, long_mp4, segments = None, None, []
    clips = [clip for s in scenes for clip in s["clips"]]
    waves = [s["wav"] for s in scenes]
    intro_len = outro_len = 0.0

    if shorts_only:
        # Each scene is its own video: nothing to concatenate, and a
        # title card would eat the first seconds a Short lives on.
        print(f"[render] shorts mode: {len(scenes)} standalone videos")
    else:
        if brand.get("channel_name"):
            reference = scenes[0]["wav"]        # match Piper's exact wav format
            try:
                seconds = float(brand.get("intro_seconds") or 0)
                if seconds > 0:
                    card = BUILD / "intro.mp4"
                    render.card(card, seconds, vid["width"], vid["height"], vid["fps"],
                                brand["channel_name"], brand.get("intro_subtitle", ""),
                                BUILD)
                    clips.insert(0, card)
                    waves.insert(0, voice.silence(reference, BUILD / "intro.wav", seconds))
                    # Set last: the caption offset must only move once the clip
                    # it is offsetting against actually exists.
                    intro_len = seconds

                seconds = float(brand.get("outro_seconds") or 0)
                if seconds > 0:
                    card = BUILD / "outro.mp4"
                    render.card(card, seconds, vid["width"], vid["height"], vid["fps"],
                                brand.get("outro_text", "Thanks for watching"),
                                brand.get("outro_subtitle", ""), BUILD)
                    clips.append(card)
                    waves.append(voice.silence(reference, BUILD / "outro.wav", seconds))
                    outro_len = seconds
            except RuntimeError as exc:
                # drawtext needs a font fontconfig can resolve, which is the one
                # part of the pipeline that varies by machine. Cards are
                # decoration; losing them must not lose a finished video.
                print(f"[render] branding cards skipped: {exc}")

        if reel:
            total = sum(scene["duration"] for scene in scenes)
            _join(clips, BUILD / "long_mute.mp4", animated, anim_cfg)
            long_mp4 = BUILD / "long.mp4"
            render.mux_music(BUILD / "long_mute.mp4", music, long_mp4,
                             beat_start, total)
            print(f"[render] reel {total:.1f}s on {track['title']}")
        else:
            # Captions start after the intro, or they run against the title card.
            segments, at = [], intro_len
            for scene in scenes:
                segments.append((scene["narration"], at, scene["duration"]))
                at += scene["duration"]

            srt = BUILD / "long.srt"
            render.srt_for(segments, srt)
            _join(clips, BUILD / "long_mute.mp4", animated, anim_cfg)
            render.concat(waves, BUILD / "long.wav", BUILD, "a")

            long_mp4 = BUILD / "long.mp4"
            render.mux(
                BUILD / "long_mute.mp4", BUILD / "long.wav", srt, long_mp4,
                render.style_for(render.LONG_STYLE, niche.get("language"))
            )
            if bed:
                with_bed = BUILD / "long_bed.mp4"
                render.add_bed(long_mp4, bed[1], with_bed)
                long_mp4 = with_bed
            print(f"[render] long-form {(at + outro_len) / 60:.1f} min")

    # 4. Publish the long-form, then the Shorts that point back at it.
    youtube = yt.client(
        need("YT_CLIENT_ID"), need("YT_CLIENT_SECRET"), need("YT_REFRESH_TOKEN")
    )
    rejected = _report_rejections(youtube, state)

    privacy = cfg["upload"]["privacy"]
    # Where videos are filed can differ from where topics are mined: an
    # established channel keeps its own category even when the research
    # looks elsewhere.
    upload_category = (cfg["upload"].get("category_id")
                       or niche.get("category_id")
                       or cfg["research"]["category_id"])
    # CC-BY imagery has to be credited; cc0/pdm does not, but crediting
    # everything is simpler than tracking which is which.
    description = _describe(script, scenes, segments, used, cfg)
    if reel:
        # CC0 asks for no credit; giving it anyway costs one line and
        # answers the first comment every music reel gets.
        description += f"\n\nMusic: {track['title']} (public domain, CC0)"
    elif bed:
        description += f"\n\nMusic: {bed[0]['title']} (public domain, CC0)"

    if not shorts_only:
        title = script["title"]
        if single:
            title = f"{title} #Shorts"[:100]
        long_id = yt.upload(
            youtube, long_mp4, title, description,
            script["tags"], privacy, upload_category,
            synthetic=animated and bool(anim_clips),
        )
        print(f"[upload] {'reel' if reel else 'animated short' if animated else 'mix short' if mix else 'long-form'} "
              f"https://youtu.be/{long_id}")

        if single:
            _set_short_thumbnail(
                youtube, long_id,
                script.get("thumbnail_text") or " ".join(script["title"].split()[:4]),
                scenes[0]["clips"][0], brand.get("channel_name", ""))
        else:
            _set_thumbnail(
                youtube, long_id, script,
                _thumbnail_source(script, scenes, azure, image_api, vid), brand,
            )

    short_ids = []
    for i, scene in enumerate(scenes):
        if single:
            break          # the video just uploaded is the Short
        if not shorts_only and not scene.get("short_worthy"):
            continue

        # Re-animate from the original stills, not the landscape clips, so
        # the vertical crop is taken at full resolution rather than upscaled
        # from an already-cropped 1080-tall frame.
        span = scene["duration"] / len(scene["sources"])
        verticals = []
        for k, source in enumerate(scene["sources"]):
            piece = BUILD / f"short{i:02d}_{k}.mp4"
            if source["footage"]:
                render.video_clip(
                    source["path"], piece, span,
                    cfg["shorts"]["width"], cfg["shorts"]["height"], vid["fps"],
                )
            else:
                (render.poster_clip if source.get("poster") else render.still_clip)(
                    source["path"], piece, span,
                    cfg["shorts"]["width"], cfg["shorts"]["height"], vid["fps"],
                    motion=i * len(scene["sources"]) + k,
                )
            verticals.append(piece)

        short_mute = BUILD / f"short{i:02d}_mute.mp4"
        if len(verticals) == 1:
            short_mute = verticals[0]
        else:
            render.concat(verticals, short_mute, BUILD, f"sv{i:02d}")

        short_srt = BUILD / f"short{i:02d}.srt"
        render.srt_for([(scene["narration"], 0.0, scene["duration"])], short_srt, 4)

        short_mp4 = BUILD / f"short{i:02d}.mp4"
        render.mux(
            short_mute, scene["wav"], short_srt, short_mp4,
            render.style_for(render.SHORT_STYLE, niche.get("language"))
        )

        # A failed Short must not take the run down with it. The long-form
        # is already published by this point, and the state file below is
        # the only record that it was -- losing it means the next run
        # repeats today's topic and the workflow loses its keep-alive
        # commit. YouTube caps uploads per day, so this is routine rather
        # than exceptional.
        try:
            # In shorts mode each scene is its own video with its own
            # title, and there is no long-form to point back at.
            if shorts_only:
                title = f"{scene.get('title') or script['title']} #Shorts"
                body = description
            else:
                title = f"{script['title']} #Shorts"
                body = f"Full video: https://youtu.be/{long_id}\n\n{description}"
            # Counted off successful uploads, not the scene index: if the
            # first Short fails, the second should go out now rather than
            # sit scheduled behind a video that does not exist.
            when = _publish_at(
                len(short_ids), cfg["upload"].get("stagger_hours", 0), privacy)
            short_ids.append(yt.upload(
                youtube, short_mp4, title[:100], body,
                script["tags"], privacy, upload_category, publish_at=when,
            ))
            print(f"[upload] short https://youtu.be/{short_ids[-1]}"
                  + (f"  (scheduled {when})" if when else ""))
            if shorts_only:
                _set_short_thumbnail(
                    youtube, short_ids[-1],
                    scene.get("thumbnail_text") or script.get("thumbnail_text")
                    or " ".join(title.split()[:4]),
                    short_mute, brand.get("channel_name", ""))
        except Exception as exc:
            print(f"[upload] short {i:02d} failed: {str(exc)[:160]}")
            if "uploadLimitExceeded" in str(exc):
                print("[upload] daily upload limit reached, skipping the rest")
                break

    # 5. Record it. This commit also keeps the scheduled workflow alive --
    #    GitHub disables cron on repos with 60 days of no activity.
    state["topics"].append(script["topic"])
    entry = {
        "date": date.today().isoformat(),
        "niche": niche["name"],
        "topic": script["topic"],
        "title": script["title"],
        # Every title actually published, so the next run can be told
        # not to reuse their shapes. In shorts mode these are the ones
        # viewers see; script["title"] is only the run's working label.
        "titles": [s.get("title") for s in scenes if s.get("title")],
        "long": long_id,          # None in shorts mode
        "animated": animated,     # kept out of the niche rotation
        # The top episode this run covered, so the next one skips it.
        # Only kept if it really was one of the offered keys.
        # Only keys that really were offered: one the model invented
        # would exclude nothing and could block a real episode later.
        "episodes": [k for k in (script.get("episode_keys") or [])
                     if k in {e["key"] for e in best}],
        "format": "reel" if reel else "versus" if versus else mode,
        **({"series": niche.get("show")} if niche.get("shows") else {}),
        "shorts": short_ids,
        # Kept so a copyright dispute months from now has evidence.
        "images": used,
    }
    state["videos"].append(entry)
    if rejected:
        state.setdefault("rejected", []).extend(rejected)
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2) + "\n")


if __name__ == "__main__":
    main()
