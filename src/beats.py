"""Find a track's beat, so a reel can cut on it.

Cuts that land on the beat are most of what makes a music reel feel
edited rather than assembled. The public-domain tracks used here do not
publish a tempo, so it is measured: decode to mono, take the loudness
envelope, find the repeating period by autocorrelation, then the phase
that puts cuts on the strongest hits.

Deliberately simple -- a reel needs cuts within a few hundredths of a
second of a beat, not a DJ-grade beat map.
"""

import subprocess

import numpy as np

RATE = 11025          # plenty for rhythm, and cheap to decode
HOP = 256             # ~23 ms per envelope frame


def _decode(path, start=0.0, seconds=None):
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-i", str(path)]
    if seconds:
        cmd += ["-t", f"{seconds:.2f}"]
    cmd += ["-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def _onsets(samples):
    """Rises in loudness, one value per HOP. Beats live in the rises."""
    frames = len(samples) // HOP
    rms = np.sqrt((samples[:frames * HOP].reshape(frames, HOP) ** 2).mean(1))
    return np.maximum(np.diff(rms, prepend=rms[0]), 0)


def analyse(path, window=30.0, lo_bpm=70, hi_bpm=180):
    """(start, period) in seconds: where the music proper begins, and the
    length of one beat.

    `start` skips a quiet intro -- the first point the track reaches half
    its typical loudness -- then is moved onto the nearest strong beat, so
    the first cut lands on one.
    """
    whole = _decode(path)
    frames = len(whole) // HOP
    rms = np.sqrt((whole[:frames * HOP].reshape(frames, HOP) ** 2).mean(1))
    loud = np.flatnonzero(rms >= 0.5 * np.median(rms[rms > 0]))
    start = (loud[0] * HOP / RATE) if len(loud) else 0.0

    env = _onsets(_decode(path, start, window))
    env = env - env.mean()
    fps = RATE / HOP
    lags = np.arange(int(fps * 60 / hi_bpm), int(fps * 60 / lo_bpm) + 1)
    scores = [float(np.dot(env[:-lag], env[lag:])) for lag in lags]
    lag = int(lags[int(np.argmax(scores))])

    # Refine. Measured in whole envelope frames (~23 ms) a period is up
    # to ~2% out, which drifts audibly across an 8-beat cut. The repeat
    # eight beats later carries the same frame error spread over eight
    # beats, and a parabola through its peak resolves below one frame.
    far = range(8 * lag - 6, 8 * lag + 7)
    ac = np.array([float(np.dot(env[:-k], env[k:])) for k in far])
    i = int(np.argmax(ac))
    shift = 0.0
    if 0 < i < len(ac) - 1:
        a, b, c = ac[i - 1], ac[i], ac[i + 1]
        shift = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) else 0.0
    period = (far[i] + shift) / 8 / fps

    # Phase: the offset within one period whose beat grid collects the
    # most onset energy.
    # Sampled on the refined (fractional) grid, so the phase is not
    # chosen against the coarse period it just replaced.
    steps = np.arange(int((len(env) / fps) / period)) * period * fps
    best, best_sum = 0.0, -np.inf
    for p in range(int(period * fps) + 1):
        idx = np.round(steps + p).astype(int)
        total = env[idx[idx < len(env)]].sum()
        if total > best_sum:
            best, best_sum = p, total
    start += best / fps
    return start, period


def cut_length(period, clip_seconds, beats=(16, 8, 4, 2)):
    """The longest whole number of beats that still fits inside a clip."""
    for n in beats:
        if n * period <= clip_seconds:
            return n * period
    return period
