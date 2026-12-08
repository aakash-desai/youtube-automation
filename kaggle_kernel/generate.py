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
    "negative": "blurry, low quality, watermark, text, caption, logo, "
                "distorted face, extra limbs, static image",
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
    """Host RAM this process holds. Kaggle kills the kernel near ~29."""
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

    # from_pretrained resolves the pipeline class out of the model's own
    # model_index.json, so swapping model_id to a different video model
    # needs no change here.
    # The VAE has to be fp32 when the rest runs in fp16, or decode
    # returns an all-black video -- and it has to be LOADED that way,
    # not cast afterwards. Casting a loaded one earns "casting directly
    # with to() can lead to inconsistent results", which persisted
    # whichever side of enable_model_cpu_offload() the cast sat on; the
    # warning means what it says, and diffusers' own Wan example loads
    # the VAE separately for exactly this reason.
    parts = {}
    if dtype is torch.float16:
        try:
            parts["vae"] = AutoModel.from_pretrained(
                PARAMS["model_id"], subfolder="vae", dtype=torch.float32)
            print("[gpu] VAE loaded in fp32", flush=True)
        except Exception as exc:
            print(f"[gpu] no separate fp32 VAE ({type(exc).__name__}: "
                  f"{str(exc)[:100]})", flush=True)

    # `dtype`, not `torch_dtype`: diffusers deprecated the old name and
    # removes it at 1.0, and nothing here pins a diffusers version.
    pipe = DiffusionPipeline.from_pretrained(
        PARAMS["model_id"], dtype=dtype, **parts)

    # Last resort only: if the separate fp32 load above failed, a cast
    # is still better than an fp16 decode, warning and all.
    vae = getattr(pipe, "vae", None)
    if vae is not None and dtype is torch.float16 and "vae" not in parts:
        pipe.vae.to(torch.float32)
        print("[gpu] VAE cast to fp32 (fallback)", flush=True)
    for trick in ("enable_tiling", "enable_slicing"):
        if hasattr(vae, trick):
            getattr(vae, trick)()

    # Embed every prompt now, then throw the text encoder away.
    #
    # VRAM is not the only budget on Kaggle and this is the one that
    # killed a run: cpu_offload keeps every component resident in HOST
    # RAM, and both Wan repos are ~30 GB mostly because UMT5-XXL is
    # ~11 GB of them. Against Kaggle's ~29 GB that leaves nothing for
    # decode buffers, and the kernel is killed rather than erroring.
    # The encoder is dead weight once the embeddings exist.
    #
    # Done before enable_model_cpu_offload() on purpose: hooks own the
    # module once installed, and dropping a hooked module is messier
    # than briefly putting an 11 GB encoder on a 14.6 GiB card alone.
    embedded = []
    try:
        pipe.text_encoder.to("cuda")
        for prompt in PARAMS["prompts"]:
            embedded.append(pipe.encode_prompt(
                prompt=prompt, negative_prompt=PARAMS["negative"],
                device="cuda"))
        pipe.text_encoder = None
        gc.collect()
        torch.cuda.empty_cache()
        print(f"[gpu] {len(embedded)} prompts embedded, text encoder freed",
              flush=True)
    except Exception as exc:
        # Not every pipeline exposes encode_prompt the same way. Falling
        # back costs RAM, not correctness.
        print(f"[gpu] keeping text encoder ({type(exc).__name__}: "
              f"{str(exc)[:120]})", flush=True)
        embedded = []

    print(f"[ram] {_rss_gib():.1f} GiB resident", flush=True)

    # Keeps one module on the GPU at a time -- the VAE is evicted while
    # the transformer runs. This is the thing that makes a 5B video
    # model fit in 15 GiB at all.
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
            worded = ({"prompt_embeds": embedded[i][0],
                       "negative_prompt_embeds": embedded[i][1]}
                      if embedded else
                      {"prompt": prompt, "negative_prompt": PARAMS["negative"]})
            result = pipe(
                **worded,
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
