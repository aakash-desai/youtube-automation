"""Animated clips from a free Kaggle GPU, as a batch kernel.

The shape is different from Replicate's and that is unavoidable. A
Replicate call is per-clip: ask, wait a minute, get a video. A Kaggle
kernel is a whole machine that boots, downloads ten gigabytes of model
weights and then runs -- so asking it for one clip at a time would pay
that setup once per clip. Everything is generated in a single run.

Auth is the KAGGLE_API_TOKEN environment variable, holding the KGAT_
token from kaggle.com/settings/api. The older KAGGLE_USERNAME/KAGGLE_KEY
pair is a different credential format and does not apply; `owner` below
is the account name, which is public and lives in config.yaml.
"""

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "kaggle_kernel" / "generate.py"

# The line in the template that carries the run's parameters. Replacing
# a marker beats templating the whole file: the template stays valid
# Python that can be pasted straight into the Kaggle editor to debug.
MARKER = "PARAMS = {"

# Lives here rather than in config.yaml: it is not a knob anyone wants
# to turn, it is a list of the ways these models fail.
# Wan's published negative prompt, minus "style, works, paintings",
# which would push against the anime and game looks some strands ask
# for. "Bright tones, overexposed" is aimed at exactly the washed-out
# sky the first test clips had.
NEGATIVE = ("bright tones, overexposed, static, blurred details, subtitles, "
            "overall gray, worst quality, low quality, JPEG compression "
            "residue, ugly, incomplete, extra fingers, poorly drawn hands, "
            "poorly drawn faces, deformed, disfigured, misshapen limbs, "
            "fused fingers, still picture, messy background, three legs, "
            "many people in the background, walking backwards, watermark, "
            "text, logo")

POLL_SECONDS = 30
# Kaggle reports these while the kernel is still alive. Anything else --
# "complete", "error", "cancelAcknowledged" -- ends the wait.
RUNNING = ("queued", "running")


def _kaggle(*args, timeout=900):
    """One CLI call. Raises with the output on any non-zero exit."""
    proc = subprocess.run(["kaggle", *args], capture_output=True,
                          text=True, timeout=timeout)
    out = f"{proc.stdout}\n{proc.stderr}".strip()
    if proc.returncode != 0:
        # The tail, not the head: a Python traceback names its cause on
        # the last line, and the first 400 characters are just the stack.
        raise RuntimeError(f"kaggle {' '.join(args)} failed: ...{out[-700:]}")
    return out


def _status(ref):
    """The kernel's current status word, lowercased."""
    out = _kaggle("kernels", "status", ref, timeout=120)
    # Older CLIs print `has status "running"`; current ones print
    # `KernelWorkerStatus.RUNNING`. Reading the enum's class name as the
    # status made the first real run stop waiting after zero minutes.
    found = re.search(r'status\s+"?(?:[A-Za-z]+\.)?([A-Za-z_]+)"?', out)
    if not found:
        raise RuntimeError(f"could not read a status from: {out[:200]}")
    return found.group(1).lower()


def _stage(workdir, params, owner, slug, machine):
    """Write the kernel folder the CLI pushes: source plus metadata."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    source = TEMPLATE.read_text(encoding="utf-8")
    head, marker, tail = source.partition(MARKER)
    if not marker:
        raise RuntimeError(f"{TEMPLATE.name} no longer contains {MARKER!r}")
    # Everything from the marker to the closing brace is the default
    # block; drop it and substitute this run's values.
    tail = tail.split("\n}\n", 1)[1]
    (workdir / "generate.py").write_text(
        f"{head}PARAMS = {json.dumps(params, indent=4)}\n{tail}",
        encoding="utf-8")

    (workdir / "kernel-metadata.json").write_text(json.dumps({
        "id": f"{owner}/{slug}",
        "title": slug.replace("-", " ").title(),
        "code_file": "generate.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": True,
        "enable_gpu": True,
        # The model weights are pulled from Hugging Face at run time, so
        # without this the kernel starts and immediately cannot reach
        # anything. Needs a phone-verified Kaggle account.
        "enable_internet": True,
        "machine_shape": machine,
    }, indent=2), encoding="utf-8")
    return workdir


def push(params, owner, slug, workdir, machine="NvidiaTeslaT4"):
    """Start the kernel and return its ref without waiting for it.

    The weekly video's clips take longer than a GitHub job may run, so
    one job pushes them and a later one collects them.
    """
    ref = f"{owner}/{slug}"
    params = {"negative": NEGATIVE, **params}
    _stage(Path(workdir), params, owner, slug, machine)
    print(f"[kaggle] pushing {ref} ({len(params['prompts'])} clips, "
          f"{machine})")
    print(f"[kaggle] {_kaggle('kernels', 'push', '-p', str(workdir))}")
    return ref


def collect(ref, out_dir, timeout_minutes, expected):
    """Wait for a pushed kernel, then return its clips in prompt order.

    Returns {prompt_index: Path}. Short of the number asked for is a
    normal outcome, not an error: a clip that fails or comes back black
    is left out so the caller falls back to a still for that scene.
    """
    out_dir = Path(out_dir)
    deadline = time.monotonic() + timeout_minutes * 60
    status, waited = "queued", 0
    while status in RUNNING:
        if time.monotonic() > deadline:
            raise RuntimeError(
                f"{ref} still {status} after {timeout_minutes} minutes")
        time.sleep(POLL_SECONDS)
        waited += POLL_SECONDS
        status = _status(ref)
        print(f"[kaggle] {status} ({waited // 60}m)", flush=True)

    # Outputs are fetched even on "error": the kernel writes each clip as
    # it finishes, so a run that died on the last prompt still has the
    # earlier ones, and they are already paid for in GPU time.
    # Clear first: build/ survives between local runs, and a clip left
    # over from last month would be silently adopted as this month's --
    # the filenames are positional, so it would land in a scene it was
    # never written for.
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in list(out_dir.glob("clip*.mp4")) + [out_dir / "report.json"]:
        stale.unlink(missing_ok=True)

    try:
        _kaggle("kernels", "output", ref, "-p", str(out_dir), "--force",
                "--quiet")
    except RuntimeError as exc:
        if status == "complete":
            raise
        raise RuntimeError(f"{ref} finished as {status!r} with no "
                           f"retrievable output: {exc}") from None

    report = out_dir / "report.json"
    if report.exists():
        for entry in json.loads(report.read_text()):
            if entry.get("error"):
                print(f"[kaggle] clip {entry['index']}: {entry['error']}")

    clips = {}
    for path in sorted(out_dir.glob("clip*.mp4")):
        index = int(re.search(r"clip(\d+)", path.name).group(1))
        clips[index] = path
    print(f"[kaggle] {len(clips)}/{expected} clips retrieved")
    if not clips:
        raise RuntimeError(f"{ref} finished as {status!r} and produced "
                           "no usable clips")
    return clips


def available():
    """Whether the CLI is installed. The token is checked by the CLI."""
    return shutil.which("kaggle") is not None


def generate(params, owner, slug, out_dir, workdir,
             machine="NvidiaTeslaT4", timeout_minutes=120):
    """Run the kernel and return the clips it produced, in prompt order."""
    ref = push(params, owner, slug, workdir, machine)
    return collect(ref, out_dir, timeout_minutes, len(params["prompts"]))
