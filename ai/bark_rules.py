"""Alert rule for barks: only a sustained, intense episode is worth a notification.

The dogs bark at everyone who walks past, so a single loud bark (or a person in frame)
says little. An episode is a run of logged barks with short gaps; it alerts once when it
has lasted long enough and is loud at the microphone, i.e. the dog next to that camera is
the one barking, not a distant one.

Pure logic (no torch, no I/O except the small cooldown stamp) so it can be replayed
against the logs.
"""

import pathlib

import numpy as np


def peak_db(pcm: bytes) -> float:
    """Loudness (dBFS) of the loudest 20 ms frames of 16-bit mono 32 kHz audio."""
    x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    n = 640
    if len(x) < n:
        return -120.0
    rms = np.sqrt((x[:len(x) // n * n].reshape(-1, n) ** 2).mean(1))
    return float(np.percentile(20 * np.log10(rms + 1e-6), 98))


class BarkEpisode:
    """Tracks the current run of barks for one camera."""

    def __init__(self, sustain_seconds: float, gap_seconds: float) -> None:
        self.sustain = sustain_seconds
        self.gap = gap_seconds
        self.start = 0.0
        self.last = 0.0
        self.scores: list[float] = []
        self.peaks: list[float] = []
        self.alerted = False

    def add(self, now: float, score: float, peak: float) -> None:
        """Register a logged bark, starting a new episode after a long enough silence."""
        if not self.scores or now - self.last > self.gap:
            self.start = now
            self.scores = []
            self.peaks = []
            self.alerted = False
        self.last = now
        self.scores.append(score)
        self.peaks.append(peak)

    @property
    def duration(self) -> float:
        return self.last - self.start

    @property
    def mean_score(self) -> float:
        return sum(self.scores) / len(self.scores) if self.scores else 0.0

    @property
    def mean_peak(self) -> float:
        return sum(self.peaks) / len(self.peaks) if self.peaks else -120.0

    def should_alert(self, threshold: float, min_peak: float) -> bool:
        return (not self.alerted
                and self.duration >= self.sustain
                and self.mean_score >= threshold
                and self.mean_peak >= min_peak)


def cooldown_ok(stamp: pathlib.Path, now: float, seconds: float) -> bool:
    """True if no camera alerted recently (several microphones hear the same dog)."""
    try:
        return now - float(stamp.read_text()) >= seconds
    except (OSError, ValueError):
        return True


def mark_alert(stamp: pathlib.Path, now: float) -> None:
    try:
        stamp.write_text(str(now))
    except OSError:
        pass  # worst case: one duplicate notification
