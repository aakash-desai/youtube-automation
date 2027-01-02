"""End-to-end check of the weekly long-form video, both phases.

Runs the real weekly.py -- real ffmpeg rendering and state bookkeeping --
with the outside services faked: YouTube, the script model, the voice,
the wiki, Kaggle and the music download. Scenes are narrated at 10.5s (chapters need 10s)
instead of ~30s so the render takes a minute, not ten.

    python tests/test_weekly.py

Needs ffmpeg and ffprobe on PATH.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
for name in ("YOUTUBE_API_KEY", "GEMINI_API_KEY", "YT_CLIENT_ID",
             "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
    os.environ[name] = "test"

import main  # noqa: E402
import weekly  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="ytweekly_"))
FIX = WORK / "fixtures"
FIX.mkdir()
main.BUILD = WORK / "build"
main.STATE = WORK / "state.json"
weekly.PENDING = WORK / "weekly" / "pending.json"
main.STATE.write_text(json.dumps({"topics": [], "videos": []}))


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def probe(path, entries):
    return json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", entries, "-of", "json",
         str(path)], capture_output=True, text=True, check=True).stdout)


ff("-f", "lavfi", "-i", "testsrc2=s=1920x1080", "-frames:v", "1", str(FIX / "wide.png"))
ff("-f", "lavfi", "-i", "testsrc2=s=800x1700", "-frames:v", "1", str(FIX / "tall.png"))
ff("-f", "lavfi", "-i", "testsrc2=s=1024x576:r=16", "-t", "5", "-pix_fmt", "yuv420p",
   str(FIX / "clip.mp4"))
ff("-f", "lavfi", "-i", "sine=f=220:d=30", str(FIX / "music.mp3"))

cfg = main.yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
wk = cfg["weekly"]
N = int(wk["scenes"])
calls = {}


def fake_script(cfg_, azure, prompt):
    calls["prompt"] = prompt
    return {"title": "Zoro: The Man Who Never Lost His Way", "description": "A test.",
            "topic": "zoro-deep-dive", "tags": ["one piece", "zoro"],
            "thumbnail_text": "WHY HE NEVER LOSES", "thumbnail_visual": "x",
            "scenes": [{"narration": f"Scene {k} says something about him.",
                        "visual_query": f"he turns, scene {k}",
                        "chapter": f"Part {k}", "short_worthy": False,
                        # One scene about someone with no pictures: borrows.
                        "character": "Nobody" if k == 5 else
                                     "Monkey D. Luffy" if k % 7 == 3 else "Roronoa Zoro"}
                       for k in range(N + 2)]}   # two extra: must be cut


def fake_find(show, who, agent, want=8, override=None):
    if who == "Nobody":
        return []
    return [{"url": f"https://{override}.fandom.com/{who[:4]}{k}.png",
             "title": f"File:{who} {k}.png", "kind": "anime" if k % 2 else "manga",
             "width": 1920 if k % 2 else 800, "height": 1080 if k % 2 else 1700}
            for k in range(10)]


def fake_download(url, out, agent):
    calls.setdefault("downloads", []).append(url)
    shutil.copy(FIX / ("wide.png" if int(url[-5]) % 2 else "tall.png"), out)
    return out


def fake_push(params, owner, slug, workdir, machine="NvidiaTeslaT4"):
    calls["params"] = params
    calls["slug"] = slug
    return f"{owner}/{slug}"


def fake_collect(ref, out_dir, timeout_minutes, expected):
    # Two clips failed on Kaggle: those scenes must fall back to pictures.
    return {j: FIX / "clip.mp4" for j in range(expected) if j not in (2, 5)}


def fake_narrate(scenes, cfg_, azure, voice_name=None):
    for i, scene in enumerate(scenes):
        wav = main.BUILD / f"scene{i:02d}.wav"
        ff("-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "10.5", str(wav))
        scene["wav"], scene["duration"] = wav, 10.5


class FakeResponse:
    content = (FIX / "music.mp3").read_bytes()

    def raise_for_status(self):
        pass


weekly.research.find_topics = lambda key, cfg_: []
weekly.demand.searched_for = lambda seeds, region: []
main._write_script = fake_script
weekly.official_images.find = fake_find
weekly.official_images.download = fake_download
weekly.kaggle_clips.push = fake_push
weekly.kaggle_clips.collect = fake_collect
main._narrate = fake_narrate
main.requests.get = lambda *a, **k: FakeResponse()
weekly.yt.client = lambda *a: object()
weekly.yt.upload = lambda yt_, path, title, description, tags, privacy, category, synthetic=False: (
    calls.update(upload={"path": Path(path), "title": title,
                         "description": description, "synthetic": synthetic}) or "wk1")
main.yt.set_thumbnail = lambda yt_, vid, path: calls.setdefault("covers", []).append(Path(path))

# --- start -------------------------------------------------------------
weekly.start()
plan = json.loads(weekly.PENDING.read_text())
show = cfg["niches"][0]["shows"][0]
assert plan["series"] == show, plan["series"]
assert "CHARACTER DEEP DIVE" in calls["prompt"] and f"exactly {N} scenes" in calls["prompt"]
assert len(plan["script"]["scenes"]) == N, len(plan["script"]["scenes"])
p = calls["params"]
assert calls["slug"] == wk["slug"]
assert len(p["prompts"]) == len(p["frames"]) == int(wk["clips"]), len(p["prompts"])
assert plan["clip_scenes"][0] == 0 and plan["clip_scenes"][-1] == N - 1, plan["clip_scenes"]
assert (p["width"], p["height"]) == (wk["kaggle"]["width"], wk["kaggle"]["height"])
assert p["prompts"][0].startswith(f"official {show} TV anime art style"), p["prompts"][0]
size = probe(main.BUILD / "first00.jpg", "stream=width,height")["streams"][0]
assert (size["width"], size["height"]) == (wk["kaggle"]["width"], wk["kaggle"]["height"]), size
assert all(len(v) == int(wk["images_per_scene"]) for v in plan["shots"].values())
assert "Nobo" not in json.dumps(plan["shots"]["5"]), "scene 5 should borrow Zoro's pictures"
print(f"START OK   {show}: {N} scenes, {len(p['prompts'])} clips pushed from official frames")

# A second start while one is pending must refuse, not overwrite.
try:
    weekly.start()
    raise AssertionError("second start overwrote the pending plan")
except SystemExit:
    pass

# --- finish ------------------------------------------------------------
weekly.finish()
up = calls["upload"]
v = probe(up["path"], "stream=codec_type,width,height:format=duration")
dur = float(v["format"]["duration"])
streams = {s["codec_type"]: s for s in v["streams"]}
assert (streams["video"]["width"], streams["video"]["height"]) == (1920, 1080), streams
assert "audio" in streams
assert abs(dur - N * 10.5) < 1.0, dur
assert up["synthetic"], "clips are generated: must be flagged"
assert f"{show} official artwork via" in up["description"], up["description"]
assert "Part 0" in up["description"] and "0:00" in up["description"], "no chapters"
assert "(public domain, CC0)" in up["description"]
assert calls.get("covers"), "no thumbnail"
state = json.loads(main.STATE.read_text())
entry = state["videos"][-1]
assert entry["format"] == "weekly" and entry["weekly_series"] == show and "series" not in entry
assert not weekly.PENDING.exists(), "plan not cleared"
# The weekly video must not take a turn from the regular rotation.
assert main._todays_niche(cfg, state)["name"] == cfg["niches"][0]["name"]
print(f"FINISH OK  {dur / 60:.1f} min at 1920x1080, chapters, credits, music, cover, state recorded")

# The next week moves on to the next series.
calls.clear()
weekly.start()
assert json.loads(weekly.PENDING.read_text())["series"] != show
print("ROTATE OK  next week is a different series")
print("\nweekly OK")
