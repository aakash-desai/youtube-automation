"""Text-to-video clips, generated on a free Kaggle GPU.

Pushed and run by src/kaggle_clips.py. It also runs unchanged pasted
into the Kaggle editor, which is the right way to debug it -- a batch
kernel only tells you "error", while the editor shows the traceback.

Why Kaggle: Azure cannot generate video at any price (its only video
model is deprecated and everything else in the catalogue bills through
Marketplace, which a Visual Studio credit excludes), and Replicate
bills a card. Kaggle gives 30 GPU-hours a week for a phone number.

The directory is called kaggle_kernel/ and not kaggle/ on purpose: a
top-level kaggle/ would shadow the `kaggle` pip package for anything
run from the repo root.
"""

# Replaced wholesale by kaggle_clips.generate before the push. Left as a
# real dict so the file stays valid Python and can be opened in Kaggle.
#
# These defaults are deliberately a one-minute smoke test, not the real
# thing: a T4 run at full settings takes 8-32 minutes depending on the
# model, which is far too slow to debug against. Whether the output is
# BLACK does not depend on resolution, frame count or step count -- it
# is a precision and dtype question -- so get a non-black clip here
# first and only then raise the numbers to see how it actually looks.
PARAMS = {
    "model_id": "Wan-AI/Wan2.2-TI2V-5B-Diffusers",
    "prompts": ["a paper boat drifting down a rain-filled gutter at night"],
    "width": 256,
    "height": 448,
    "seconds": 1,
    "fps": 16,
    "steps": 6,
    # Classifier-free guidance. The model default (5.0) gave a kitten
    # with blown-out, oversaturated colour at 480x832 on a T4.
    "guidance": 3.5,
    "negative": "blurry, low quality, watermark, text, caption, logo, "
                "distorted face, extra limbs, static image",
    # Optional, one image URL per prompt: each clip starts from that
    # picture (image-to-video) instead of from text alone. Used for the
    # series' official screenshots, so the character keeps their face.
    "images": [],
    "agent": "yt-autopilot/1.0 (+https://github.com/aakash-desai/youtube-automation)",
}

import gc
import json
import os
import resource
import subprocess
import sys
import traceback
from pathlib import Path


def _rss_gib():
    """Peak host RAM this process has held. Kaggle restarts near ~29."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20

# Must be set before CUDA initialises. Video models allocate a few very
# large tensors among many small ones, which fragments the heap badly --
# the first OOM here reported 3.36 GiB free and still failed a 6 GiB
# allocation. Suggested by that error message.
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

OUT = Path("/kaggle/working")

# A clip that comes back black is worse than no clip. The pipeline can
# fall back to a generated still for a missing file, but it cannot tell
# a black video from a deliberately dark one, so a black Short would go
# out as-is. fp16 on a Turing card is where this happens, so it is
# measured rather than hoped about.
MIN_LUMA = 6.0

PACKAGES = ["diffusers", "transformers", "accelerate", "ftfy",
            "imageio", "imageio-ffmpeg"]


def _first_frame(url, width, height):
    """An image URL as an RGB frame of exactly width x height.

    Cropped to cover, anchored near the top: a wiki's infobox picture is
    a tall full-body shot, and a centre crop kept the torso and cut the
    face -- the model then invented one (31 Dec smoke test).
    """
    import io
    import urllib.request
    from PIL import Image, ImageOps
    req = urllib.request.Request(url, headers={"User-Agent": PARAMS["agent"]})
    with urllib.request.urlopen(req, timeout=60) as r:
        image = Image.open(io.BytesIO(r.read())).convert("RGB")
    return ImageOps.fit(image, (width, height), Image.LANCZOS,
                        centering=(0.5, 0.1))


def main():
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U",
                    *PACKAGES], check=True)

    import numpy as np
    import torch
    from diffusers import AutoModel, DiffusionPipeline
    from diffusers.utils import export_to_video

    device = torch.cuda.get_device_properties(0)
    print(f"[gpu] {device.name}, {device.total_memory / 2**30:.1f} GiB",
          flush=True)

    # Compute capability, not torch.cuda.is_bf16_supported(). That call
    # is not the question it looks like: it returns True on a T4,
    # because CUDA will emulate bf16 on a card that has no bf16 tensor
    # cores, and the emulated path is slow and a known source of NaNs.
    # bf16 tensor cores arrive with Ampere, which is sm_80.
    major, minor = torch.cuda.get_device_capability()
    dtype = torch.bfloat16 if major >= 8 else torch.float16
    print(f"[gpu] sm_{major}{minor}, dtype {dtype}", flush=True)

    model_id = PARAMS["model_id"]

    # Loaded in two stages so the text encoder and the video model are
    # never in host RAM at the same time.
    #
    # Kaggle gives about 29 GB of RAM and restarts the kernel, with no
    # error, when a process goes over. Both Wan repos are ~30 GB, and
    # the biggest single piece is the UMT5-XXL text encoder (~11 GB),
    # which is only needed for the few seconds it takes to turn the
    # prompts into embeddings. Loading the whole pipeline and freeing
    # the encoder afterwards does not help -- the peak has already
    # happened by then. That is what the previous version did, and it
    # still restarted.
    #
    # The pipeline class still comes from the model's own
    # model_index.json, so swapping model_id needs no change here.
    #
    # Stage 1: tokenizer and text encoder only. Embed, then free.
    print("[load] stage 1: text encoder only", flush=True)
    encoder = DiffusionPipeline.from_pretrained(
        model_id, transformer=None, vae=None, dtype=dtype)
    encoder.text_encoder.to("cuda")
    embedded = []
    # no_grad: without it every encoder activation is kept for a
    # backward pass that never happens.
    with torch.no_grad():
        for prompt in PARAMS["prompts"]:
            pos, neg = encoder.encode_prompt(
                prompt=prompt, negative_prompt=PARAMS["negative"],
                device="cuda")
            # UMT5 in fp16 can overflow to inf, which turns every later
            # step into NaN and the clip black. Checking here names the
            # component that broke, instead of leaving it to the luma
            # check minutes later.
            if not (torch.isfinite(pos).all() and torch.isfinite(neg).all()):
                print("[diag] prompt embeddings are non-finite -- the text "
                      "encoder overflowed in fp16", flush=True)
            embedded.append((pos, neg))
    del encoder
    gc.collect()
    torch.cuda.empty_cache()
    print(f"[load] {len(embedded)} prompts embedded, encoder freed  "
          f"(RAM peak so far {_rss_gib():.1f} GiB)", flush=True)

    # Stage 2: the video model and the VAE, nothing else.
    #
    # The VAE has to be fp32 when the rest runs in fp16, or decode
    # returns an all-black video -- and it has to be LOADED that way,
    # not cast afterwards ("casting directly with to() can lead to
    # inconsistent results"). diffusers' own Wan example loads the VAE
    # separately for exactly this reason.
    print("[load] stage 2: transformer + VAE", flush=True)
    parts = {"text_encoder": None, "tokenizer": None}
    if dtype is torch.float16:
        parts["vae"] = AutoModel.from_pretrained(
            model_id, subfolder="vae", dtype=torch.float32)
    # `dtype`, not `torch_dtype`: diffusers deprecated the old name and
    # removes it at 1.0, and nothing here pins a diffusers version.
    images = PARAMS.get("images") or []
    pipe = None
    if images:
        # TI2V-5B does text and image-to-video with one set of weights;
        # the image-to-video pipeline class is what takes the picture.
        # If it will not load, text-only clips beat no clips.
        try:
            from diffusers import WanImageToVideoPipeline
            pipe = WanImageToVideoPipeline.from_pretrained(
                model_id, dtype=dtype, **parts)
            print("[load] image-to-video pipeline", flush=True)
        except Exception as exc:
            print(f"[load] image-to-video failed, text only: {exc}"[:300],
                  flush=True)
            images = []
    if pipe is None:
        pipe = DiffusionPipeline.from_pretrained(model_id, dtype=dtype, **parts)
    for trick in ("enable_tiling", "enable_slicing"):
        if hasattr(pipe.vae, trick):
            getattr(pipe.vae, trick)()
    print(f"[load] done  (RAM peak so far {_rss_gib():.1f} GiB)", flush=True)

    # Keeps one module on the GPU at a time -- the VAE is evicted while
    # the transformer runs. This is the thing that makes a 5B video
    # model fit in 15 GiB at all.
    if images:
        # Image-to-video gives every video token its own timestep
        # embedding, which with the whole 10 GB transformer resident ran a
        # 576x1024 clip out of memory by 0.3 GiB (31 Dec smoke test).
        # Block-level offload keeps one transformer block on the card at
        # a time -- ~9 GiB freed for a couple of minutes' transfers a clip.
        cuda, cpu = torch.device("cuda"), torch.device("cpu")
        pipe.transformer.enable_group_offload(
            onload_device=cuda, offload_device=cpu,
            offload_type="block_level", num_blocks_per_group=1)
        # The VAE stays on the card: leaf-level offload re-sent every
        # layer for every decode tile and made one clip take 59 minutes
        # at a 2.8 GiB peak.
        pipe.vae.to(cuda)
        print("[load] group offload (image-to-video)", flush=True)
    else:
        pipe.enable_model_cpu_offload()

    # Deliberately not printed before the first clip: cpu_offload moves
    # nothing to the card until a forward pass asks for it, so free VRAM
    # at this point reads as a near-empty GPU whatever the model's size.
    # The peak below is the number that says how much headroom there is.
    torch.cuda.reset_peak_memory_stats()

    fps = int(PARAMS["fps"])
    # Wan-family models want 4n+1 frames and silently misbehave otherwise.
    frames = int(PARAMS["seconds"]) * fps
    frames = frames - (frames % 4) + 1
    print(f"[plan] {len(PARAMS['prompts'])} clips, {frames} frames at "
          f"{fps}fps, {PARAMS['width']}x{PARAMS['height']}", flush=True)

    # Black output says only "something produced NaN". This says which
    # half: latents that are already non-finite on the first step rule
    # the VAE out, because the VAE has not run yet -- it is the text
    # encoder or the transformer. Costs one tensor scan per clip and
    # reports inside the first 20 seconds rather than after 8 minutes.
    broke_at = {}

    def on_step(_pipe, step, _timestep, kwargs):
        latents = kwargs.get("latents")
        if (latents is not None and "step" not in broke_at
                and not torch.isfinite(latents).all()):
            broke_at["step"] = step
            print(f"[diag] latents went non-finite at step {step}", flush=True)
        return kwargs

    report = []
    for i, prompt in enumerate(PARAMS["prompts"]):
        entry = {"index": i, "prompt": prompt}
        broke_at.clear()
        try:
            extra = {}
            if images:
                extra["image"] = _first_frame(images[i], int(PARAMS["width"]),
                                              int(PARAMS["height"]))
                entry["image"] = images[i]
            # Embeddings, not words: the text encoder no longer exists.
            result = pipe(
                **extra,
                prompt_embeds=embedded[i][0],
                negative_prompt_embeds=embedded[i][1],
                width=int(PARAMS["width"]),
                height=int(PARAMS["height"]),
                num_frames=frames,
                num_inference_steps=int(PARAMS["steps"]),
                guidance_scale=float(PARAMS.get("guidance", 5.0)),
                callback_on_step_end=on_step,
            )
            clip = result.frames[0]
            # 0-255, whatever the pipeline returned. diffusers' default
            # output is float frames in 0-1, and measuring those against a
            # 0-255 threshold discarded every clip as "black" -- three
            # runs' worth, including a normal 76/255 frame.
            pixels = np.asarray(clip, dtype=np.float32)
            if pixels.max() <= 1.0:
                pixels = pixels * 255.0
            luma = float(pixels.mean())
            entry["luma"] = round(luma, 2)

            if luma < MIN_LUMA:
                # Deliberately writes no file: a missing clip falls back
                # to a generated still, a black one does not.
                entry["error"] = f"near-black output (luma {luma:.1f})"
                print(f"[clip {i}] DISCARDED -- {entry['error']}", flush=True)
                # Which half produced the black. Latents that stayed
                # finite all the way through leave only the decoder.
                entry["broke_at"] = broke_at.get("step")
                print("[diag] " + (
                    f"latents failed at step {broke_at['step']} -- "
                    "transformer, not the VAE" if "step" in broke_at else
                    "latents stayed finite to the end -- the VAE decode is "
                    "what produced black"), flush=True)
            else:
                path = OUT / f"clip{i:02d}.mp4"
                export_to_video(clip, str(path), fps=fps)
                entry["file"] = path.name
                print(f"[clip {i}] {path.name}  luma {luma:.1f}", flush=True)
        except Exception as exc:
            # One failed clip must not cost the whole run: the others are
            # already written and the pipeline fills gaps with stills.
            entry["error"] = f"{type(exc).__name__}: {exc}"[:300]
            print(f"[clip {i}] FAILED -- {entry['error']}", flush=True)
            traceback.print_exc()

        peak = torch.cuda.max_memory_allocated() / 2**30
        total = torch.cuda.get_device_properties(0).total_memory / 2**30
        print(f"[clip {i}] peak {peak:.1f} of {total:.1f} GiB", flush=True)
        entry["peak_gib"] = round(peak, 1)

        report.append(entry)
        torch.cuda.reset_peak_memory_stats()
        torch.cuda.empty_cache()

    (OUT / "report.json").write_text(json.dumps(report, indent=2))
    made = sum(1 for e in report if e.get("file"))
    print(f"[done] {made}/{len(report)} clips", flush=True)
    if not made:
        raise SystemExit("every clip failed -- see the per-clip errors above")


main()
