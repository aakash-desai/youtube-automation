"""End-to-end check of the mix, animated and reel formats.

Runs the real main.py -- real ffmpeg rendering, real beat detection,
real state bookkeeping -- with only the outside services faked: YouTube,
the script model, the voice, the image model, Kaggle and the music
download. Fixtures are generated with ffmpeg, so nothing is fetched.

    python tests/test_formats.py

Needs ffmpeg and ffprobe on PATH. Takes about a minute.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

for name in ("YOUTUBE_API_KEY", "GEMINI_API_KEY", "YT_CLIENT_ID",
             "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN", "KAGGLE_API_TOKEN"):
    os.environ[name] = "test"
for name in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_KEY", "AZURE_SPEECH_KEY"):
    os.environ.pop(name, None)

import main  # noqa: E402

# A local variable named like an imported module hides that module for
# the whole function: `images = None` in main() broke images.client() on
# a path this test does not reach (31 Dec run 53050618224).
import ast  # noqa: E402
_tree = ast.parse((ROOT / "src" / "main.py").read_text(encoding="utf-8"))
_mods = {a.asname or a.name.split(".")[0] for n in _tree.body
         if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
_shadow = [(n.id, n.lineno) for n in ast.walk(_tree)
           if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id in _mods]
assert not _shadow, f"main.py assigns to imported module names: {_shadow}"

WORK = Path(tempfile.mkdtemp(prefix="ytfmt_"))
FIX = WORK / "fixtures"
FIX.mkdir()


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def probe(path, entries):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", entries,
                          "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


# --- fixtures -----------------------------------------------------------
# A generated clip as Kaggle returns it: 480x832, 16fps, 81 frames.
for i in range(6):
    ff("-f", "lavfi", "-i", f"testsrc2=size=480x832:rate=16:duration=5.0625",
       "-vf", f"hue=h={i * 60}", "-pix_fmt", "yuv420p", str(FIX / f"clip{i}.mp4"))
ff("-f", "lavfi", "-i", "testsrc2=size=1024x1536:duration=1",
   "-frames:v", "1", str(FIX / "still.png"))

# 120 bpm click track with a 1.5s quiet intro, standing in for the music.
sr, bpm = 44100, 120
y = 0.01 * np.random.default_rng(0).standard_normal(sr * 40)
for k in range(int((40 - 1.8) * bpm / 60)):
    i = int((1.8 + k * 60 / bpm) * sr)
    n = int(0.05 * sr)
    y[i:i + n] += 0.8 * np.sin(2 * np.pi * 90 * np.arange(n) / sr) * np.exp(-np.arange(n) / 600)
with wave.open(str(FIX / "music.wav"), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
    w.writeframes((np.clip(y, -1, 1) * 32767).astype(np.int16).tobytes())


# --- fakes --------------------------------------------------------------
calls = {}


def script_for(prompt):
    reel = "music reel" in prompt
    n = 6 if reel else (4 if "animated clip" in prompt else 3)
    return {"title": "Three Things", "description": "A test.", "topic": "t",
            "tags": ["anime", "test"], "thumbnail_text": "x", "thumbnail_visual": "x",
            "episode_keys": [],
            "scenes": [{"narration": "" if reel else "One short sentence about an item here.",
                        "visual_query": f"scene {k}", "chapter": "", "short_worthy": False,
                        "character": "Roronoa Zoro"}
                       for k in range(n)]}


def fake_narrate(scenes, cfg, azure, voice_name=None):
    for i, scene in enumerate(scenes):
        wav = main.BUILD / f"scene{i:02d}.wav"
        ff("-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "4.2", str(wav))
        scene["wav"], scene["duration"] = wav, 4.2


def fake_image(i, scene, src, vid, azure, image_api, used, shot=None):
    shutil.copy(FIX / "still.png", src)
    return {"id": f"img{i}-{shot}", "credit": "", "generated": True}


def fake_kaggle(params, owner, slug, out_dir, workdir, machine, timeout):
    calls["prompts"] = params["prompts"]
    calls["size"] = (params["width"], params["height"])
    calls["frames"] = params.get("frames")
    return {i: FIX / f"clip{i}.mp4" for i in range(len(params["prompts"]))}


class FakeResponse:
    content = (FIX / "music.wav").read_bytes()

    def raise_for_status(self):
        pass


def fake_upload(yt, path, title, description, tags, privacy, category,
                publish_at=None, synthetic=False):
    calls.setdefault("uploads", []).append(
        {"path": Path(path), "title": title, "description": description,
         "synthetic": synthetic})
    return f"vid{len(calls['uploads'])}"


main.research.find_topics = lambda key, cfg: [
    {"title": "Trending thing", "channel": "C", "views": 100000, "multiple": 4.0}]
main.demand.searched_for = lambda seeds, region: []
main.top_eps.top_episodes = lambda **k: []
def fake_generate(key, model, prompt, fallbacks=()):
    calls["prompt"] = prompt
    return script_for(prompt)


# No wiki images unless a test hands some out, so the other formats
# exercise the generated fallback.
OFFICIAL = []
main.official_images.find = lambda show, who, agent, want=8, override=None: [
    {"url": f"https://{override}.fandom.com/{k}.png", "title": f"File:{who} {k}.png",
     "kind": "anime", "width": 1920, "height": 1080} for k in range(len(OFFICIAL))]
def fake_download(url, out, agent):
    calls.setdefault("downloads", []).append(url)
    shutil.copy(OFFICIAL[int(url.rsplit("/", 1)[1].split(".")[0]) % len(OFFICIAL)], out)


main.official_images.download = fake_download
main.script_gen.generate = fake_generate
main._narrate = fake_narrate
main._scene_image = fake_image
main.kaggle_clips.generate = fake_kaggle
main.kaggle_clips.available = lambda: True
main.requests.get = lambda *a, **k: FakeResponse()
main.yt.client = lambda *a: object()
main.yt.upload = fake_upload
main.yt.statuses = lambda yt, ids: {}
main.yt.wait_processed = lambda yt, vid, minutes=15: True
main.yt.set_thumbnail = lambda yt, vid, path: calls.setdefault("covers", []).append(Path(path))


def run(mode, state):
    """One pipeline run in a fresh build dir, against a given state."""
    calls.clear()
    main.BUILD = WORK / f"build_{mode}_{len(list(WORK.glob('build_*')))}"
    main.STATE = WORK / "state.json"
    main.STATE.write_text(json.dumps(state))
    if mode == "mix":
        os.environ.pop("YT_MODE", None)
    else:
        os.environ["YT_MODE"] = "animated"
    main.main()
    return json.loads(main.STATE.read_text())


def fresh_state(animated_done=0):
    return {"topics": [], "videos": [
        {"animated": True, "niche": "x", "format": "animated"}
        for _ in range(animated_done)]}


cfg = main.yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
niches = cfg["animate"]["niches"]
rotation = [x for r in range(max(x.get("weight", 1) for x in niches))
            for x in niches if x.get("weight", 1) > r]
names = [x["name"] for x in rotation]

# --- 1. regular (video.mode from config) --------------------------------
state = run("mix", fresh_state())
assert len(calls["uploads"]) == 1, calls["uploads"]
up = calls["uploads"][0]
v = probe(up["path"], "stream=codec_type,width,height:format=duration")
kinds = {s["codec_type"] for s in v["streams"]}
w, h = next((s["width"], s["height"]) for s in v["streams"] if s["codec_type"] == "video")
assert (w, h) == (1080, 1920) and kinds == {"video", "audio"}, v
assert up["title"].endswith("#Shorts") and not up["synthetic"], up
assert state["videos"][-1]["format"] == cfg["video"]["mode"]
first = cfg["niches"][0]
if first.get("shows"):
    assert state["videos"][-1].get("series") == first["shows"][0], state["videos"][-1]
    assert f"this video is about {first['shows'][0]}" in calls["prompt"], "series not in prompt"
cover = probe(calls["covers"][0], "stream=width,height")["streams"][0]
assert (cover["width"], cover["height"]) == (1080, 1920), cover
# Captions burned in: the finished Short must differ from its caption-free
# source in the caption band. Every regular Short once shipped without
# them because the margin pushed them off the frame.
def band(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", "1", "-i", str(path),
                          "-frames:v", "1", "-vf", "crop=1080:900:0:1000",
                          "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).astype(float)
source = up["path"].with_name("short00_mute.mp4")
if not source.exists():                      # one picture: no concat step
    source = up["path"].with_name("short00_0.mp4")
diff = abs(band(up["path"]) - band(source)).mean()
assert diff > 2, f"no captions in the Short (band diff {diff:.2f})"
print(f"REGULAR OK     {cfg['video']['mode']}: 1 vertical Short, {float(v['format']['duration']):.1f}s, narrated, not flagged synthetic")

# --- 2. animated mix (second slot of the weighted rotation) ------------
plain = next(i for i, n in enumerate(rotation) if not n.get("format"))
state = run("animated", fresh_state(animated_done=plain))
up = calls["uploads"][0]
assert up["synthetic"], "animated upload not flagged as synthetic media"
assert len(calls.get("covers", [])) == 1, "animated Short got no cover"
if cfg["animate"].get("music_bed"):
    assert "(public domain, CC0)" in up["description"], "music bed not credited"
    assert up["path"].name == "long_bed.mp4", up["path"]
assert calls["size"] == (cfg["animate"]["kaggle"]["width"], cfg["animate"]["kaggle"]["height"]), calls["size"]
entry = state["videos"][-1]
assert entry["niche"] == names[plain] and entry["format"] == "animated", entry
style = rotation[plain]["clip_style"].strip()
quality = cfg["animate"]["kaggle"]["quality"].strip()
assert calls["prompts"][0].endswith(f"{style}, scene 0, {quality}"), calls["prompts"][0]
if rotation[plain].get("characters") and rotation[plain].get("shows"):
    # Real-character anime asks for the series' own art style first.
    assert calls["prompts"][0].startswith(f"official {rotation[plain]['shows'][0]} TV anime art style"), calls["prompts"][0]
print(f"ANIMATED OK    {entry['niche']}, 4 clips at {calls['size'][0]}x{calls['size'][1]}, style + quality on every prompt, synthetic flag set")

# --- 2b. the same anime video with the series' official images --------
if rotation[plain].get("official_images"):
    ff("-f", "lavfi", "-i", "testsrc2=s=1920x1080", "-frames:v", "1", str(FIX / "wide.png"))
    OFFICIAL[:] = [FIX / "wide.png"] * 12
    state = run("animated", fresh_state(animated_done=plain))
    OFFICIAL.clear()
    up = calls["uploads"][0]
    frames = calls.get("frames") or []
    assert len(frames) == 4, len(frames)
    first = main.BUILD / "first00.jpg"
    size = probe(first, "stream=width,height")["streams"][0]
    assert (size["width"], size["height"]) == (cfg["animate"]["kaggle"]["width"], cfg["animate"]["kaggle"]["height"]), size
    assert len(set(calls["downloads"])) == 4, f"an image was reused: {calls['downloads']}"
    assert up["synthetic"], "animated clips not flagged as synthetic media"
    show = state["videos"][-1]["series"]
    assert f"{show} official artwork via {rotation[plain]['wikis'][show]}.fandom.com" in up["description"], up["description"]
    assert "Roronoa Zoro" in calls["prompt"] or '"character"' in calls["prompt"], "prompt does not ask for characters"
    w, h = (probe(up["path"], "stream=width,height")["streams"][0][k] for k in ("width", "height"))
    assert (w, h) == (cfg["shorts"]["width"], cfg["shorts"]["height"]) or (w, h) == (cfg["animate"]["kaggle"]["width"], cfg["animate"]["kaggle"]["height"]), (w, h)
    print(f"OFFICIAL OK    {show}: 4 clips animated from 4 different wiki images, credited, {w}x{h}")

# --- 3. reel --------------------------------------------------------------
# The reel may be weighted out of the rotation; force it so the format
# stays tested and can be switched back on.
import yaml as _yaml
class _OnlyReel:
    @staticmethod
    def safe_load(text):
        c = _yaml.safe_load(text)
        for niche in c["animate"]["niches"]:
            niche["weight"] = 1 if niche["name"] == "anime-reel" else 0
        return c
main.yaml = _OnlyReel
state = run("animated", fresh_state())
main.yaml = _yaml
up = calls["uploads"][0]
entry = state["videos"][-1]
assert entry["format"] == "reel" and entry["niche"] == "anime-reel", entry
reel_size = next(n for n in niches if n["name"] == "anime-reel").get("kaggle", {})
assert calls["size"] == (reel_size.get("width"), reel_size.get("height")), calls["size"]
v = probe(up["path"], "stream=codec_type:format=duration")
dur = float(v["format"]["duration"])
cut = 8 * 0.5                         # 8 beats at 120 bpm fits a 5s clip
assert {s["codec_type"] for s in v["streams"]} == {"video", "audio"}, v
assert abs(dur - 6 * cut) < 0.15, dur
assert "Music: Blood Eagle (public domain, CC0)" in up["description"], up["description"]
assert not (main.BUILD / "long.srt").exists(), "a reel should have no captions"
print(f"REEL OK        6 cuts x {cut:.1f}s = {dur:.2f}s on the beat at {calls['size'][0]}x{calls['size'][1]}, music credited, no captions")

# --- 4. rotation ----------------------------------------------------------
regular = main._todays_niche(cfg, fresh_state(animated_done=3))["name"]
assert regular == cfg["niches"][0]["name"], regular
print(f"ROTATION OK    animated posts do not move the regular rotation ({regular})")

shutil.rmtree(WORK, ignore_errors=True)
print("\nall formats OK")
