"""Assemble scenes into a finished video with ffmpeg."""

import subprocess
from pathlib import Path

LONG_STYLE = (
    "FontName=DejaVu Sans,Fontsize=16,Bold=1,PrimaryColour=&H00FFFFFF,"
    "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,"
    "Alignment=2,MarginV=40"
)
SHORT_STYLE = (
    "FontName=DejaVu Sans,Fontsize=22,Bold=1,PrimaryColour=&H0000FFFF,"
    "OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=0,"
    "Alignment=2,MarginV=420"
)


def run(args):
    """Run ffmpeg, surfacing its own error text when it fails.

    check=True alone raises CalledProcessError, whose message names the
    command but not the reason, so a rejected filter graph reads only as
    "returned non-zero exit status 1". ffmpeg explains itself on stderr.
    """
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode == 0:
        return

    tail = "\n".join((proc.stderr or "").strip().splitlines()[-15:])
    raise RuntimeError(
        f"ffmpeg exited {proc.returncode}\n"
        f"  command: {' '.join(str(a) for a in args)}\n"
        f"  stderr tail:\n{tail}"
    )


# How far a still travels over its scene. 12% is enough to read as motion
# without the crop visibly racing across the frame on a long scene.
ZOOM = 0.12

# Title/outro cards. Dark background so white text carries, and the same
# encode settings as scene clips so the concat demuxer can stream-copy.
CARD_BG = "0x0B1020"
CARD_FONT = "DejaVu Sans"


def card(out, seconds, width, height, fps, title, subtitle="", workdir="."):
    """Render a plain text card: big title, optional smaller subtitle.

    Text goes through textfile= rather than text=, because drawtext treats
    colons, backslashes and quotes as syntax and channel names are user
    input. A file sidesteps the escaping problem entirely.
    """
    work = Path(workdir)
    big = max(28, int(height * 0.075))
    small = max(20, int(height * 0.038))

    title_file = work / "card_title.txt"
    title_file.write_text(title, encoding="utf-8")

    # Centred as a block: with a subtitle the title sits slightly high.
    offset = small if subtitle else 0
    layers = [
        f"drawtext=font='{CARD_FONT}':textfile='{title_file.as_posix()}'"
        f":fontcolor=white:fontsize={big}:x=(w-text_w)/2:y=(h-text_h)/2-{offset}"
    ]
    if subtitle:
        sub_file = work / "card_sub.txt"
        sub_file.write_text(subtitle, encoding="utf-8")
        layers.append(
            f"drawtext=font='{CARD_FONT}':textfile='{sub_file.as_posix()}'"
            f":fontcolor=0xBFC7D5:fontsize={small}"
            f":x=(w-text_w)/2:y=(h-text_h)/2+{big}"
        )

    run([
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"color=c={CARD_BG}:s={width}x{height}:d={seconds:.3f}:r={fps}",
        "-vf", ",".join(layers) + ",setsar=1",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", str(out),
    ])


# Thumbnails. YouTube wants 1280x720 and rejects anything over 2MB; a JPEG
# at this size and quality lands around 300KB.
THUMB_W, THUMB_H = 1280, 720
THUMB_CHARS = 13          # characters per line before wrapping
THUMB_LINES = 3


def _wrap(text, width, max_lines):
    """Greedy wrap. drawtext does no wrapping of its own."""
    lines, current = [], ""
    for word in (text or "").split():
        trial = f"{current} {word}".strip()
        if current and len(trial) > width:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] += "..."
    return lines


def thumbnail(src, out, text, channel="", workdir="."):
    """A scene still, darkened, with large text across the bottom.

    The still is already downloaded and already credited in the
    description, so this costs nothing extra and raises no new licence
    question.
    """
    work = Path(workdir)
    lines = _wrap(text, THUMB_CHARS, THUMB_LINES)
    if not lines:
        raise ValueError("thumbnail text is empty")

    # DejaVu Sans averages roughly 0.6em per character, so size the text to
    # the longest line rather than guessing and overflowing the frame.
    longest = max(len(line) for line in lines)
    size = max(44, min(112, int((THUMB_W - 140) / (0.6 * longest))))

    text_file = work / "thumb_text.txt"
    text_file.write_text("\n".join(lines), encoding="utf-8")

    scrim_top = int(THUMB_H * 0.42)
    layers = [
        f"scale={THUMB_W}:{THUMB_H}:force_original_aspect_ratio=increase",
        f"crop={THUMB_W}:{THUMB_H}",
        # Stock photos are unpredictably bright. A scrim keeps white text
        # legible without having to measure the image.
        f"drawbox=x=0:y={scrim_top}:w=iw:h={THUMB_H - scrim_top}"
        f":color=black@0.5:t=fill",
        f"drawtext=font='{CARD_FONT}':textfile='{text_file.as_posix()}'"
        f":fontcolor=white:fontsize={size}:line_spacing={int(size * 0.18)}"
        f":borderw={max(3, size // 16)}:bordercolor=black"
        f":x=56:y=h-56-text_h",
    ]

    if channel:
        channel_file = work / "thumb_channel.txt"
        channel_file.write_text(channel, encoding="utf-8")
        layers.append(
            f"drawtext=font='{CARD_FONT}':textfile='{channel_file.as_posix()}'"
            f":fontcolor=0xFFD166:fontsize=38:borderw=3:bordercolor=black"
            f":x=56:y=46"
        )

    run([
        "ffmpeg", "-y", "-i", str(src),
        "-vf", ",".join(layers),
        "-frames:v", "1", "-q:v", "3", str(out),
    ])


def still_clip(src, out, seconds, width, height, fps, zoom_in=True):
    """Animate a still into a clip of exactly `seconds` (Ken Burns).

    zoompan resamples the source once per output frame, so feeding it an
    image already at the target size makes the drifting crop window step
    visibly. Upscaling to 2x first gives it room to interpolate smoothly.

    Alternating the direction per scene stops a dozen identical slow
    zoom-ins reading as a slideshow.
    """
    frames = max(1, round(seconds * fps))
    step = ZOOM / frames
    peak = 1 + ZOOM
    big_w, big_h = width * 2, height * 2

    if zoom_in:
        expr = f"min(zoom+{step:.8f},{peak:.4f})"
    else:
        # zoompan starts every run at zoom=1, so frame 0 is pinned to the
        # peak explicitly and the rest walk back down to 1.
        expr = f"if(eq(on,0),{peak:.4f},max(zoom-{step:.8f},1.0))"

    run([
        "ffmpeg", "-y", "-loop", "1", "-i", str(src),
        "-t", f"{seconds:.3f}", "-an",
        "-vf", (
            f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase,"
            f"crop={big_w}:{big_h},"
            f"zoompan=z='{expr}':d={frames}"
            f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":s={width}x{height}:fps={fps},"
            f"setsar=1"
        ),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", str(out),
    ])


def concat(paths, out, workdir, name):
    """Concatenate same-codec files without re-encoding."""
    listing = Path(workdir) / f"{name}.txt"
    listing.write_text(
        "".join(f"file '{Path(p).resolve().as_posix()}'\n" for p in paths)
    )
    run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
        "-c", "copy", str(out),
    ])


def mux(video, audio, srt, out, style):
    """Burn captions in and attach the narration track."""
    srt_arg = Path(srt).resolve().as_posix().replace(":", "\\:")
    run([
        "ffmpeg", "-y", "-i", str(video), "-i", str(audio),
        "-vf", f"subtitles='{srt_arg}':force_style='{style}'",
        "-c:v", "libx264", "-preset", "medium", "-crf", "21",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
        "-shortest", str(out),
    ])


def srt_for(segments, path, words_per_cue=7):
    """Write an SRT from (text, start, duration) segments.

    Piper gives us one wav per scene, so we know each scene's exact start and
    length but not where individual words fall. Splitting each scene's text
    into short cues and apportioning its duration by character count tracks
    the speech closely enough to read naturally, with no alignment model.
    """
    lines = []
    index = 1

    for text, start, duration in segments:
        words = text.split()
        cues = [
            " ".join(words[i:i + words_per_cue])
            for i in range(0, len(words), words_per_cue)
        ]
        total = sum(len(c) for c in cues) or 1
        at = start

        for cue in cues:
            span = duration * len(cue) / total
            lines.append(
                f"{index}\n{_ts(at)} --> {_ts(at + span)}\n{cue}\n"
            )
            index += 1
            at += span

    Path(path).write_text("\n".join(lines), encoding="utf-8")


def _ts(seconds):
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
