"""The weekly long-form anime video: one character's story, 10-12 minutes.

By request, one proper (16:9, non-Short) anime video a week. Two phases,
because its animated clips take longer than a GitHub job may run:

    python src/weekly.py start    # Friday: script, images, start the clips
    python src/weekly.py finish   # Saturday: collect, narrate, build, upload

`start` leaves its plan in weekly/pending.json for `finish`; weekly.yml
commits it in between. The clips are Kaggle image-to-video, each starting
from an official screenshot (the daily Shorts' method); every other shot
is an official screenshot or manga panel with camera motion.
"""

import json
import math
import sys
from datetime import date

import yaml

import demand
import kaggle_clips
import main
import official_images
import render
import research
import script_gen
import upload as yt

PENDING = main.ROOT / "weekly" / "pending.json"


def _config():
    cfg = yaml.safe_load((main.ROOT / "config.yaml").read_text(encoding="utf-8"))
    wk = cfg["weekly"]
    niche = next(n for n in cfg["niches"] if n["name"] == wk["niche"])
    return cfg, wk, niche


def _spread(n, k):
    """k scene indices spread evenly over n scenes, always including the
    first (the hook) and the last (the payoff)."""
    if k >= n:
        return list(range(n))
    return sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


def _pictures(show, wiki, scenes, per):
    """Official images for every scene: {scene index: [image, ...]}.

    Each character's pictures are fetched once and dealt out in turn;
    a long video uses more than a wiki page holds, so a pool that runs
    out starts again. Anime screenshots, widest first, lead the pool,
    because a clip's first frame is a 16:9 crop of the scene's first
    picture. A character with no pictures borrows the main character's.
    """
    pools, cursor, out = {}, {}, {}
    for scene in scenes:
        who = (scene.get("character") or "").strip()
        if who and who not in pools:
            found = official_images.find(show, who, official_images.AGENT,
                                         want=60, override=wiki)
            found.sort(key=lambda f: (f["kind"] != "anime",
                                      -f["width"] / f["height"]))
            pools[who], cursor[who] = found, 0
    filled = [w for w in pools if pools[w]]
    if not filled:
        sys.exit(f"[weekly] no official images on {wiki}.fandom.com")
    main_character = max(filled, key=lambda w: sum(
        1 for s in scenes if (s.get("character") or "").strip() == w))
    for i, scene in enumerate(scenes):
        who = (scene.get("character") or "").strip()
        if not pools.get(who):
            who = main_character
        pool = pools[who]
        out[i] = [pool[(cursor[who] + k) % len(pool)] for k in range(per)]
        cursor[who] += per
    return out


def start():
    cfg, wk, niche = _config()
    state = main.load_state()
    main.BUILD.mkdir(exist_ok=True)
    if PENDING.exists():
        sys.exit(f"[weekly] {PENDING.name} already exists -- last week's "
                 "video was never finished; run `finish` or delete it")

    # One series a week, in the anime list's priority order, skipping a
    # series with no wiki (no official pictures to build from).
    wikis = niche.get("wikis") or {}
    shows = [s for s in niche["shows"] if s in wikis]
    done = sum(1 for v in state["videos"] if v.get("format") == "weekly")
    show = shows[done % len(shows)]
    niche = {**niche, "show": show}
    print(f"[weekly] {show}")

    search = {**cfg["research"], **niche}
    candidates = research.find_topics(main.need("YOUTUBE_API_KEY"), search)
    searched = demand.searched_for(niche.get("searches") or [], search["region"])
    prompt = script_gen.build_prompt(
        candidates, state["topics"][-40:], int(wk["scenes"]), 0, searched,
        niche=niche, illustrated=True, recent_titles=main._recent_titles(state),
        weekly=True)
    script = main._write_script(cfg, cfg.get("azure") or {}, prompt)
    script["scenes"] = script["scenes"][:int(wk["scenes"])]
    scenes = script["scenes"]
    print(f"[script] {script['title']!r} -- {len(scenes)} scenes")

    shots = _pictures(show, wikis[show], scenes, int(wk["images_per_scene"]))

    # The clips: spread across the video, each starting from its scene's
    # first picture, prompted with the scene's own motion description.
    kag = {**(cfg["animate"].get("kaggle") or {}), **(wk.get("kaggle") or {})}
    clip_scenes = _spread(len(scenes), int(wk["clips"]))
    style = (f"official {show} TV anime art style, frame from the original "
             f"anime episode, {(niche.get('clip_style') or '').strip()}")
    prompts, frames = [], []
    for i in clip_scenes:
        src = official_images.download(shots[i][0]["url"],
                                       main.BUILD / f"first{i:02d}.img",
                                       official_images.AGENT)
        frames.append(render.first_frame(src, main.BUILD / f"first{i:02d}.jpg",
                                         int(kag["width"]), int(kag["height"])))
        prompts.append(", ".join(p for p in (
            style, scenes[i]["visual_query"], (kag.get("quality") or "").strip()) if p))
    ref = kaggle_clips.push(
        {"model_id": kag["model_id"], "prompts": prompts,
         "width": int(kag["width"]), "height": int(kag["height"]),
         "seconds": int(cfg["animate"].get("seconds", 5)),
         "fps": int(kag["fps"]), "steps": int(kag["steps"]),
         "guidance": float(kag.get("guidance", 5.0)), "frames": frames},
        kag["owner"], wk["slug"], main.BUILD / "kernel_weekly",
        kag.get("machine", "NvidiaTeslaT4"))

    PENDING.parent.mkdir(exist_ok=True)
    PENDING.write_text(json.dumps({
        "date": date.today().isoformat(), "series": show, "wiki": wikis[show],
        "ref": ref, "clip_scenes": clip_scenes, "script": script,
        "shots": {str(i): v for i, v in shots.items()},
    }, indent=2) + "\n")
    print(f"[weekly] {len(clip_scenes)} clips started; plan in {PENDING.name}")


def finish():
    cfg, wk, niche = _config()
    state = main.load_state()
    main.BUILD.mkdir(exist_ok=True)
    if not PENDING.exists():
        sys.exit(f"[weekly] no {PENDING.name} -- nothing was started")
    plan = json.loads(PENDING.read_text())
    script, show, wiki = plan["script"], plan["series"], plan["wiki"]
    scenes = script["scenes"]
    vid = cfg["video"]
    width, height, fps = vid["width"], vid["height"], vid["fps"]

    # Clips missing or late are not fatal: those scenes are built from
    # pictures alone, as every other scene is.
    clips = {}
    try:
        got = kaggle_clips.collect(plan["ref"], main.BUILD / "kaggle_weekly",
                                   int(wk.get("wait_minutes", 240)),
                                   len(plan["clip_scenes"]))
        clips = {plan["clip_scenes"][j]: path for j, path in got.items()}
    except RuntimeError as exc:
        print(f"[weekly] no clips: {str(exc)[:200]}")

    main._narrate(scenes, cfg, cfg.get("azure") or {}, niche.get("voice"))

    credit = f"{show} official artwork via {wiki}.fandom.com"
    shot_seconds = float(wk.get("shot_seconds", 7))
    scene_files, used, motion, last_images, cover = [], [], 0, [], None
    for i, scene in enumerate(scenes):
        images = []
        for k, image in enumerate(plan["shots"][str(i)]):
            path = main.BUILD / f"w{i:02d}_{k}.img"
            try:
                images.append(official_images.download(
                    image["url"], path, official_images.AGENT))
                used.append({"id": image["url"], "credit": credit})
            except Exception as exc:
                print(f"[weekly] {image['title']}: {str(exc)[:80]}")
        images = images or last_images
        if not images:
            sys.exit(f"[weekly] scene {i}: no pictures")
        last_images = images
        cover = cover or images[0]

        parts, left = [], scene["duration"]
        if i in clips:
            span = min(render._duration(clips[i]), left)
            part = main.BUILD / f"w{i:02d}_clip.mp4"
            render.video_clip(clips[i], part, span, width, height, fps)
            parts.append(part)
            left -= span
        if left > 0.05:
            n = max(1, math.ceil(left / shot_seconds))
            for k in range(n):
                part = main.BUILD / f"w{i:02d}_shot{k}.mp4"
                render.poster_clip(images[k % len(images)], part, left / n,
                                   width, height, fps, motion=motion)
                motion += 1
                parts.append(part)
        scene_mp4 = main.BUILD / f"wscene{i:02d}.mp4"
        render.concat(parts, scene_mp4, main.BUILD, f"wscene{i:02d}")
        scene_files.append(scene_mp4)
        print(f"[scene {i:02d}] {scene['duration']:5.1f}s  "
              f"{'clip + ' if i in clips else ''}{len(parts) - (i in clips)} "
              f"picture shot(s)  {scene.get('character', '')}")

    segments, at = [], 0.0
    for scene in scenes:
        segments.append((scene["narration"], at, scene["duration"]))
        at += scene["duration"]
    srt = main.BUILD / "long.srt"
    render.srt_for(segments, srt)
    mute = main.BUILD / "long_mute.mp4"
    render.xfade_concat(scene_files, mute, cfg["animate"].get("transitions")
                        or ["fade"], float(cfg["animate"].get("transition_seconds", 0.35)))
    render.concat([s["wav"] for s in scenes], main.BUILD / "long.wav", main.BUILD, "a")
    long_mp4 = main.BUILD / "long.mp4"
    render.mux(mute, main.BUILD / "long.wav", srt, long_mp4,
               render.style_for(render.LONG_STYLE, niche.get("language")))

    # The music bed is optional: a failed download costs the music only.
    bed = None
    try:
        bed = main._reel_track(
            cfg["animate"].get("reel") or {}, state,
            (cfg.get("footage") or {}).get("contact", ""),
            done=sum(1 for v in state["videos"] if v.get("format") == "weekly"))
        render.add_bed(long_mp4, bed[1], main.BUILD / "long_bed.mp4")
        long_mp4 = main.BUILD / "long_bed.mp4"
    except Exception as exc:
        print(f"[music] bed skipped: {str(exc)[:120]}")
    print(f"[render] weekly {at / 60:.1f} min")

    description = main._describe(script, scenes, segments, used, cfg)
    if bed:
        description += f"\n\nMusic: {bed[0]['title']} (public domain, CC0)"
    youtube = yt.client(main.need("YT_CLIENT_ID"), main.need("YT_CLIENT_SECRET"),
                        main.need("YT_REFRESH_TOKEN"))
    category = (cfg["upload"].get("category_id") or niche.get("category_id")
                or cfg["research"]["category_id"])
    video_id = yt.upload(youtube, long_mp4, script["title"], description,
                         script["tags"], cfg["upload"]["privacy"], category,
                         synthetic=bool(clips))
    print(f"[upload] weekly https://youtu.be/{video_id}")
    # The cover is the first picture of the opening scene -- the
    # character, in the series' own art.
    main._set_thumbnail(youtube, video_id, script, cover,
                        cfg.get("branding") or {})

    state["topics"].append(script["topic"])
    state["videos"].append({
        "date": date.today().isoformat(), "niche": "anime-weekly",
        "topic": script["topic"], "title": script["title"],
        "titles": [script["title"]], "long": video_id, "animated": False,
        "format": "weekly", "weekly_series": show, "shorts": [],
        "images": used,
    })
    main.STATE.parent.mkdir(exist_ok=True)
    main.STATE.write_text(json.dumps(state, indent=2) + "\n")
    PENDING.unlink()


if __name__ == "__main__":
    {"start": start, "finish": finish}[sys.argv[1]]()
