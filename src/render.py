"""Assemble scenes into a finished video with ffmpeg."""

import base64
import subprocess
from pathlib import Path

LONG_STYLE = (
    "FontName=DejaVu Sans,Fontsize=16,Bold=1,PrimaryColour=&H00FFFFFF,"
    "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,"
    "Alignment=2,MarginV=40"
)
# Sizes and margins here are in libass's script units, not pixels: an SRT
# has no PlayResY, so libass assumes 288 and scales to the frame. The
# Short style once said MarginV=420, meant as pixels, which is above the
# top of a 288-unit frame -- every regular Short went out with no
# captions at all. 63 units is ~22% up a 1920px frame, clear of the
# Shorts UI along the bottom.
SHORT_STYLE = (
    "FontName=DejaVu Sans,Fontsize=22,Bold=1,PrimaryColour=&H0000FFFF,"
    "OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=0,"
    "Alignment=2,MarginV=63"
)


def style_for(style, language=None):
    """A caption style for the narration's language. DejaVu has no
    Devanagari; Noto Sans Devanagari has both scripts, so Hindi captions
    with English names in them render in one font."""
    if language == "hi":
        return style.replace("FontName=DejaVu Sans", "FontName=Noto Sans Devanagari")
    return style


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


# How far a still travels over its clip, as a fraction of its size.
#
# 12% spread across a whole 25-second scene measured at 3.7 average luma
# change per second -- about 1.5% on a 0-255 scale, which reads as a
# photograph rather than a video. Cutting every ~8 seconds instead, and
# zooming 30%, took that to 13-25 and clearly moves.
#
# 30% was too far though. Measured on photo-like content, 16% still gives
# 12.5-14.7 -- within 5% of what 30% gives, because the motion comes
# mostly from the pan, not the depth of the zoom. What the extra 14% did
# buy was framing: at 30% the peak shows 77% of the picture, at 16% it
# shows 86%. On a 3:2 generated image already cropped to 16:9, and with
# half the motions starting at peak zoom, that compounded into shots that
# opened looking cropped in.
ZOOM = 0.16

# Cycled per clip. Zoom alone, however strong, still looks like a slowly
# swelling photo; a drift across the frame is what registers as camera
# movement, so half the motions translate as well as scale.
MOTIONS = ("in", "out-pan-left", "in-pan-right", "in-pan-down")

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
    title_file.write_text(title, encoding="utf-8", newline="")

    # Centred as a block: with a subtitle the title sits slightly high.
    offset = small if subtitle else 0
    layers = [
        f"drawtext=font='{CARD_FONT}':textfile='{_filter_path(title_file)}'"
        f":fontcolor=white:fontsize={big}:x=(w-text_w)/2:y=(h-text_h)/2-{offset}"
    ]
    if subtitle:
        sub_file = work / "card_sub.txt"
        sub_file.write_text(subtitle, encoding="utf-8", newline="")
        layers.append(
            f"drawtext=font='{CARD_FONT}':textfile='{_filter_path(sub_file)}'"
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
# A Short's cover is vertical. YouTube shows it 9:16 on the Shorts shelf
# but crops a centred 4:5 on home and subscriptions, so the text has to
# end above that crop's bottom edge (~85% of the height), not at the foot.
SHORT_THUMB = (1080, 1920)
SHORT_THUMB_CHARS = 10

# Bands used to fake a vertical gradient under the text. Eight is enough
# that the steps are invisible once the tile is scaled down in a feed.
# Peak darkening at the very bottom of the scrim ramp.
SCRIM_MAX = 0.72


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


def _filter_path(path):
    """A path inside an ffmpeg filter argument. A Windows drive colon
    would otherwise end the option; on Linux this changes nothing."""
    return Path(path).as_posix().replace(":", "\\:")


def thumbnail(src, out, text, channel="", workdir=".", vertical=False):
    """A scene still, darkened, with large text across the bottom.

    The still is already downloaded and already credited in the
    description, so this costs nothing extra and raises no new licence
    question.
    """
    work = Path(workdir)
    w, h = SHORT_THUMB if vertical else (THUMB_W, THUMB_H)
    lines = _wrap(text, SHORT_THUMB_CHARS if vertical else THUMB_CHARS,
                  THUMB_LINES)
    if not lines:
        raise ValueError("thumbnail text is empty")

    # DejaVu Sans averages roughly 0.6em per character, so size the text to
    # the longest line rather than guessing and overflowing the frame.
    longest = max(len(line) for line in lines)
    size = max(44, min(150 if vertical else 112,
                       int((w - 140) / (0.6 * longest))))
    bottom = int(h * 0.2) if vertical else 56
    top_y = int(h * 0.12) if vertical else 46

    # newline="" stops Windows translating \n to \r\n. drawtext renders the
    # stray CR as its own line, which doubles the gap between lines.
    text_file = work / "thumb_text.txt"
    text_file.write_text("\n".join(lines), encoding="utf-8", newline="")

    layers = [
        f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos",
        f"crop={w}:{h}",
    ]
    # Pictures are unpredictably bright, so the text sits on a scrim
    # rather than relying on its outline. One box leaves a hard seam
    # across the image. Eight stacked bands of rising opacity were the
    # next attempt and are visibly stepped on any smooth background --
    # eight seams instead of one.
    #
    # geq darkens per pixel instead, so the ramp is continuous. It runs
    # on the luma plane only: dimming luma alone keeps the hue and
    # leaves colour untouched, where darkening all three planes would
    # wash the picture grey.
    scrim_top = int(h * 0.40)
    span = h - scrim_top
    layers.append(
        "geq=lum='lum(X,Y)*(1-{max}*clip((Y-{top})/{span},0,1))'"
        ":cb='cb(X,Y)':cr='cr(X,Y)'".format(
            max=SCRIM_MAX, top=scrim_top, span=span)
    )
    layers += [
        f"drawtext=font='{CARD_FONT}\\:style=Bold':textfile='{_filter_path(text_file)}'"
        f":fontcolor=white:fontsize={size}:line_spacing={int(size * 0.18)}"
        f":borderw={max(3, size // 16)}:bordercolor=black"
        f":x=56:y=h-{bottom}-text_h",
    ]

    if channel:
        channel_file = work / "thumb_channel.txt"
        channel_file.write_text(channel, encoding="utf-8", newline="")
        layers.append(
            f"drawtext=font='{CARD_FONT}':textfile='{_filter_path(channel_file)}'"
            f":fontcolor=0xFFD166:fontsize=38:borderw=3:bordercolor=black"
            f":x=56:y={top_y}"
        )

    run([
        "ffmpeg", "-y", "-i", str(src),
        "-vf", ",".join(layers),
        "-frames:v", "1", "-q:v", "3", str(out),
    ])


def first_frame(src, out, width, height):
    """An official picture as an image-to-video start frame, base64 JPEG.

    Kept near the face: a wiki's infobox picture is a tall full-body
    shot, and fitting it whole left a face too small for the model to
    hold, while a centre crop cut it off entirely and the model invented
    one (31 Dec smoke tests). A picture much taller than wide is cut to
    its top 60% -- head to waist -- before the cover crop.
    """
    run([
        "ffmpeg", "-y", "-i", str(src), "-vf", (
            "crop=w=iw:h=if(gt(ih\\,1.3*iw)\\,ih*0.6\\,ih):x=0:y=0,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase"
            f":flags=lanczos,crop={width}:{height}"),
        "-frames:v", "1", "-q:v", "2", str(out),
    ])
    return base64.b64encode(Path(out).read_bytes()).decode()


def poster_clip(src, out, seconds, width, height, fps, motion=0):
    """An official image of any shape as a moving clip.

    A 16:9 anime screenshot or a tall manga panel is fitted over a
    blurred, darkened copy of itself, then given the same slow Ken Burns
    motion as any still. Covering the frame instead would cut most of a
    landscape screenshot away.
    """
    framed = Path(out).with_suffix(".png")
    run([
        "ffmpeg", "-y", "-i", str(src), "-filter_complex", (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=24:2,eq=brightness=-0.15[blur];"
            # Up to 1.8x wider than the frame, centre kept: a 16:9
            # screenshot fitted whole would fill a third of a vertical
            # frame, and the character is almost always mid-shot.
            f"[fg]scale={int(width * 1.8)}:{height}:force_original_aspect_ratio="
            f"decrease:flags=lanczos,crop=w=min(iw\\,{width}):h=ih[img];"
            f"[blur][img]overlay=(W-w)/2:(H-h)/2"),
        "-frames:v", "1", str(framed),
    ])
    still_clip(framed, out, seconds, width, height, fps, motion)


def still_clip(src, out, seconds, width, height, fps, motion=0):
    """Animate a still into a clip of exactly `seconds` (Ken Burns).

    zoompan resamples the source once per output frame, so feeding it an
    image already at the target size makes the drifting crop window step
    visibly. Upscaling to 2x first gives it room to interpolate smoothly.

    `motion` indexes MOTIONS and is cycled by the caller, so consecutive
    clips move differently instead of a dozen identical slow zoom-ins.
    """
    frames = max(1, round(seconds * fps))
    step = ZOOM / frames
    peak = 1 + ZOOM
    big_w, big_h = width * 2, height * 2
    kind = MOTIONS[motion % len(MOTIONS)]

    if kind.startswith("out"):
        # zoompan starts every run at zoom=1, so frame 0 is pinned to the
        # peak explicitly and the rest walk back down to 1.
        zoom = f"if(eq(on,0),{peak:.4f},max(zoom-{step:.8f},1.0))"
    else:
        zoom = f"min(zoom+{step:.8f},{peak:.4f})"

    # Centred crop, used for whichever axis is not panning.
    mid_x, mid_y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    x, y = mid_x, mid_y
    if kind.endswith("pan-right"):
        x = f"(iw-iw/zoom)*on/{frames}"
    elif kind.endswith("pan-left"):
        x = f"(iw-iw/zoom)*(1-on/{frames})"
    elif kind.endswith("pan-down"):
        y = f"(ih-ih/zoom)*on/{frames}"

    run([
        "ffmpeg", "-y", "-loop", "1", "-i", str(src),
        "-t", f"{seconds:.3f}", "-an",
        "-vf", (
            f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase,"
            f"crop={big_w}:{big_h},"
            f"zoompan=z='{zoom}':d={frames}"
            f":x='{x}':y='{y}'"
            f":s={width}x{height}:fps={fps},"
            f"setsar=1"
        ),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", str(out),
    ])


def video_clip(src, out, seconds, width, height, fps, stretch_from=None):
    """Cut real footage to exactly `seconds` at the project's format.

    The whole source frame is kept. Scaling to cover the target and
    cropping the overflow is the obvious approach and it is wrong here:
    Commons is largely archival 4:3, and covering 16:9 from 4:3 throws
    away 25% of the picture height -- measured -- while a square source
    loses 44%. Subjects end up cropped out of frame.

    So the frame is fitted inside the target instead, and the gap is
    filled with a blurred, zoomed copy of the same frame rather than
    black bars. A true 16:9 source fits exactly and never sees the
    background at all, so this costs nothing in the common case.

    Every output setting matches still_clip and card -- same encoder,
    pixel format, frame rate and SAR -- because the concat demuxer
    stream-copies and will not join clips whose parameters differ.

    -stream_loop repeats a clip shorter than the segment rather than
    leaving a freeze at the end; -an drops the stock soundtrack, which
    would otherwise fight the narration.

    stretch_from is for a generated clip of known length: instead of
    looping, it is slowed down to fill the segment. A loop is invisible
    on stock footage of traffic, but a generated kitten that walks for
    five seconds and then snaps back to where it started is the most
    noticeable thing in the video. Slowed to 0.8x it just looks calm.
    """
    loop, slow = ["-stream_loop", "-1"], ""
    if stretch_from and seconds > stretch_from:
        loop, slow = [], f"setpts=PTS*{seconds / stretch_from:.4f},"
    run([
        "ffmpeg", "-y", *loop, "-i", str(src),
        "-t", f"{seconds:.3f}", "-an",
        "-filter_complex", (
            f"[0:v]{slow}split=2[bg][fg];"
            # Background: cover, then blur hard enough that no detail
            # reads as a second picture competing with the real one.
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=24:2,eq=brightness=-0.12[blur];"
            # Foreground: the entire frame, untouched apart from scale.
            # Lanczos: the generated clips arrive well under 1080 wide and
            # are upscaled, where the default bicubic visibly softens. A
            # mild luma-only unsharp then restores line edges -- checked
            # on an anime clip for halos at this strength; none.
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease"
            f":flags=lanczos,unsharp=5:5:0.6:5:5:0[clip];"
            f"[blur][clip]overlay=(W-w)/2:(H-h)/2,"
            f"fps={fps},setsar=1[v]"
        ),
        "-map", "[v]",
        # CRF 18: a reel stream-copies these clips straight into the
        # upload, and YouTube re-encodes whatever it gets, so softness
        # baked in here is never recovered. Flat anime colour bands
        # visibly at the old veryfast/23.
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p", str(out),
    ])


def _duration(path):
    return float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True,
        check=True).stdout)


def xfade_concat(paths, out, transitions, seconds=0.35):
    """Join clips with animated transitions -- zoom, swirl, wipes -- without
    moving any cut.

    xfade overlaps two clips, which would shorten the video and pull every
    caption and beat out of sync. So each clip but the last holds its final
    frame for the transition's length (tpad), and each transition starts
    exactly where the plain cut would have been: the total length and every
    boundary stay where the narration and the music expect them.
    """
    n = len(paths)
    durations = [_duration(p) for p in paths]
    parts = []
    for i in range(n):
        pad = f",tpad=stop_mode=clone:stop_duration={seconds}" if i < n - 1 else ""
        parts.append(f"[{i}:v]settb=AVTB{pad}[c{i}]")
    last, at = "[c0]", 0.0
    for i in range(1, n):
        at += durations[i - 1]
        kind = transitions[(i - 1) % len(transitions)]
        parts.append(f"{last}[c{i}]xfade=transition={kind}:duration={seconds}"
                     f":offset={at:.3f}[x{i}]")
        last = f"[x{i}]"
    args = ["ffmpeg", "-y"]
    for p in paths:
        args += ["-i", str(p)]
    run(args + [
        "-filter_complex", ";".join(parts), "-map", last,
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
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


def frame(src, out, at=0.5):
    """Grab a single frame from a rendered clip.

    Lets the thumbnail fall back to whatever the video actually opens
    with, without caring whether that scene came from a photo or footage.
    """
    run(["ffmpeg", "-y", "-ss", f"{at:.2f}", "-i", str(src),
         "-frames:v", "1", str(out)])


def mux(video, audio, srt, out, style):
    """Burn captions in and attach the narration track."""
    srt_arg = Path(srt).resolve().as_posix().replace(":", "\\:")
    run([
        "ffmpeg", "-y", "-i", str(video), "-i", str(audio),
        "-vf", f"subtitles='{srt_arg}':force_style='{style}'",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
        "-shortest", str(out),
    ])


def mux_music(video, music, out, start, seconds, fade=1.5):
    """Lay a music track under a silent video: no narration, no captions.

    `start` is where in the track to begin -- the first strong beat, so
    the first cut lands on one. The track is cut to the video's length
    with a short fade-out rather than stopping dead mid-bar. Video is
    stream-copied: it was already encoded once by concat.
    """
    run([
        "ffmpeg", "-y", "-i", str(video),
        "-ss", f"{start:.3f}", "-i", str(music),
        "-map", "0:v", "-map", "1:a", "-t", f"{seconds:.3f}",
        "-af", (f"afade=t=in:st=0:d=0.05,"
                f"afade=t=out:st={max(seconds - fade, 0):.3f}:d={fade}"),
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(out),
    ])


def add_bed(video, music, out, volume=0.12, fade=1.5):
    """Mix a music bed quietly under a narrated video's own audio.

    0.12 is about 18 dB down: present, never competing with the voice.
    The bed is looped if the video is longer than the track, faded in and
    out, and cut at the video's end. Video is stream-copied.
    """
    seconds = _duration(video)
    run([
        "ffmpeg", "-y", "-i", str(video), "-stream_loop", "-1", "-i", str(music),
        "-filter_complex", (
            f"[1:a]volume={volume},afade=t=in:st=0:d={fade},"
            f"afade=t=out:st={max(seconds - fade, 0):.3f}:d={fade}[bed];"
            f"[0:a][bed]amix=inputs=2:duration=first:normalize=0[a]"),
        "-map", "0:v", "-map", "[a]", "-t", f"{seconds:.3f}",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(out),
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
