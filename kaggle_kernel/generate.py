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
PARAMS = {
    "model_id": "Wan-AI/Wan2.1-T2V-1.3B-Diffusers",
    "prompts": ["a paper boat drifting down a rain-filled gutter at night"],
    "width": 480,
    "height": 832,
    "seconds": 5,
    "fps": 16,
    "steps": 30,
    "negative": "blurry, low quality, watermark, text, caption, logo, "
                "distorted face, extra limbs, static image",
}

import json
import os
import subprocess
import sys
import traceback
from pathlib import Path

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


def main():
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U",
                    *PACKAGES], check=True)

    import numpy as np
    import torch
    from diffusers import DiffusionPipeline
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

    # from_pretrained resolves the pipeline class out of the model's own
    # model_index.json, so swapping model_id to a different video model
    # needs no change here.
    # `dtype`, not `torch_dtype`: diffusers deprecated the old name and
    # removes it at 1.0, and nothing here pins a diffusers version.
    pipe = DiffusionPipeline.from_pretrained(PARAMS["model_id"], dtype=dtype)

    # Keeps one module on the GPU at a time -- the text encoder and VAE
    # are evicted while the transformer runs. This is the thing that
    # makes a 5B video model fit in 15 GiB at all.
    pipe.enable_model_cpu_offload()
    vae = getattr(pipe, "vae", None)
    for trick in ("enable_tiling", "enable_slicing"):
        if hasattr(vae, trick):
            getattr(vae, trick)()

    # fp16 VAE decode is the classic source of an all-black or NaN video
    # across every model in this family, and diffusers' own Wan example
    # loads the VAE in fp32 for exactly this reason. Tiling is already
    # on, which is what keeps the wider dtype affordable.
    if vae is not None and dtype is torch.float16:
        pipe.vae.to(torch.float32)
        print("[gpu] VAE upcast to fp32", flush=True)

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
    def on_step(_pipe, step, _timestep, kwargs):
        latents = kwargs.get("latents")
        if step == 0 and latents is not None and not torch.isfinite(latents).all():
            print("[diag] latents non-finite at step 0 -- text encoder or "
                  "transformer, NOT the VAE", flush=True)
        return kwargs

    report = []
    for i, prompt in enumerate(PARAMS["prompts"]):
        entry = {"index": i, "prompt": prompt}
        try:
            result = pipe(
                prompt=prompt,
                negative_prompt=PARAMS["negative"],
                width=int(PARAMS["width"]),
                height=int(PARAMS["height"]),
                num_frames=frames,
                num_inference_steps=int(PARAMS["steps"]),
                callback_on_step_end=on_step,
            )
            clip = result.frames[0]
            luma = float(np.mean([np.asarray(f, dtype=np.float32).mean()
                                  for f in clip]))
            entry["luma"] = round(luma, 2)

            if luma < MIN_LUMA:
                # Deliberately writes no file: a missing clip falls back
                # to a generated still, a black one does not.
                entry["error"] = f"near-black output (luma {luma:.1f})"
                print(f"[clip {i}] DISCARDED -- {entry['error']}", flush=True)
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
