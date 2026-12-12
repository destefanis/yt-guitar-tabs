"""Find the stretches of a performance video where the player's hands are moving.

Audio-only note detection also transcribes intros, sound clips and talking. A
guitarist's hands move while they play, so stretches of the video with almost
no motion are unlikely to contain played notes. This runs locally with FFmpeg
and NumPy and makes no model calls.
"""
import subprocess

import numpy as np

FPS = 8
WIDTH, HEIGHT = 96, 54
# A pixel counts as changed when its gray level moves by more than this.
PIXEL_DELTA = 10
# Idle stretches shorter than this are pauses inside playing, not gaps.
MIN_IDLE_SECONDS = 2.0
# Keep this much video around each active stretch so attacks at its edges stay.
PAD_SECONDS = 0.5


def activity(video, fps=FPS):
    """Return the fraction of changed pixels between consecutive frames, one value per frame."""
    raw = subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-map", "0:v:0", "-an",
        "-vf", f"fps={fps},scale={WIDTH}:{HEIGHT},format=gray", "-f", "rawvideo", "-",
    ], timeout=600)
    frames = np.frombuffer(raw, dtype=np.uint8)
    count = len(frames) // (WIDTH * HEIGHT)
    if count < 2:
        return np.zeros(0)
    frames = frames[:count * WIDTH * HEIGHT].reshape(count, HEIGHT, WIDTH).astype(np.int16)
    changed = np.abs(np.diff(frames, axis=0)) > PIXEL_DELTA
    return np.concatenate([[0.0], changed.mean(axis=(1, 2))])


def active_intervals(motion, fps=FPS, min_idle=MIN_IDLE_SECONDS, pad=PAD_SECONDS):
    """Return [start, end] second ranges with hand motion, or None when the video gives no usable signal."""
    if len(motion) < fps * 2:
        return None
    window = max(1, fps)
    smooth = np.convolve(motion, np.ones(window) / window, mode="same")
    busy = float(np.percentile(smooth, 90))
    # A still picture, or a video with no clear movement anywhere, can't tell playing from not playing.
    if busy < 0.004:
        return None
    moving = smooth > max(0.002, busy * 0.15)
    duration = len(motion) / fps
    intervals, start = [], None
    for i, value in enumerate(moving):
        if value and start is None:
            start = i
        elif not value and start is not None:
            intervals.append([start / fps, i / fps])
            start = None
    if start is not None:
        intervals.append([start / fps, duration])
    if not intervals:
        return None
    # Close short idle gaps, then pad each active stretch.
    merged = [intervals[0]]
    for begin, end in intervals[1:]:
        if begin - merged[-1][1] < min_idle:
            merged[-1][1] = end
        else:
            merged.append([begin, end])
    padded = [[max(0.0, a - pad), min(duration, b + pad)] for a, b in merged]
    # Leading and trailing idle stretches shorter than min_idle are kept.
    if padded[0][0] < min_idle:
        padded[0][0] = 0.0
    if duration - padded[-1][1] < min_idle:
        padded[-1][1] = duration
    return [[round(a, 3), round(b, 3)] for a, b in padded]


def keep_playing(notes, intervals, min_kept=0.2):
    """Split notes into (kept, dropped) by onset. Keep everything if trimming would remove most notes."""
    if not intervals or not notes:
        return notes, []
    kept = [n for n in notes if any(a <= n["start"] < b for a, b in intervals)]
    if len(kept) < len(notes) * min_kept:
        return notes, []
    dropped = [n for n in notes if not any(a <= n["start"] < b for a, b in intervals)]
    return kept, dropped


def idle_seconds(intervals, duration):
    return round(duration - sum(b - a for a, b in intervals), 3) if intervals else 0.0
