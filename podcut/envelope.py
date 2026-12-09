"""Short-time RMS envelope, used to snap cut points into silence."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import numpy as np

#: Frames computed per batch. Fixed, and independent of how the audio arrives,
#: so building the envelope from a file in chunks and building it from an array
#: already in memory produce exactly the same numbers.
FRAME_BATCH = 4096

HOP_MS = 5.0
WINDOW_MS = 20.0


class Envelope:
    """Loudness over time, at a coarse hop, so cut points can find a quiet spot.

    Built from a mono sum of the audio. `quietest_between` is the only thing the
    cut-point maths needs from it.
    """

    def __init__(self, rms: np.ndarray, hop_s: float, offset_s: float = 0.0):
        self.rms = rms
        self.hop_s = hop_s
        self.offset_s = offset_s

    @classmethod
    def from_samples(
        cls,
        samples: np.ndarray,
        sample_rate: int,
        hop_ms: float = HOP_MS,
        window_ms: float = WINDOW_MS,
    ) -> "Envelope":
        """Build from audio already in memory."""
        builder = EnvelopeBuilder(sample_rate, hop_ms=hop_ms, window_ms=window_ms)
        builder.push(samples)
        return builder.finish()

    @classmethod
    def from_file(
        cls,
        path: str | Path,
        sample_rate: int,
        channels: int,
        hop_ms: float = HOP_MS,
        window_ms: float = WINDOW_MS,
        progress: Callable[[float], None] | None = None,
        total_frames: int | None = None,
    ) -> "Envelope":
        """Build straight from a file, a chunk at a time.

        The envelope is a few megabytes; the decoded audio it is derived from is
        about 1.6 GB for a 70-minute episode. There is no reason to hold that.
        """
        from .pcm import CHUNK_FRAMES, PcmReader

        builder = EnvelopeBuilder(sample_rate, hop_ms=hop_ms, window_ms=window_ms)
        with PcmReader(path, sample_rate, channels) as src:
            while True:
                chunk = src.read(CHUNK_FRAMES)
                if len(chunk) == 0:
                    break
                builder.push(chunk)
                if progress and total_frames:
                    progress(min(1.0, src.position / total_frames))
        if progress:
            progress(1.0)
        return builder.finish()

    # -- queries ---------------------------------------------------------

    def _frame(self, t: float) -> int:
        idx = int(round((t - self.offset_s) / self.hop_s))
        return min(max(idx, 0), len(self.rms) - 1)

    def quietest_between(self, low_s: float, high_s: float) -> float:
        """Time of the lowest-RMS frame in [low_s, high_s].

        Ties go to the frame nearest the middle of the window, which keeps the
        cut close to where the padding maths wanted it.
        """
        if len(self.rms) == 0:
            return (low_s + high_s) / 2.0
        a = self._frame(low_s)
        b = self._frame(high_s)
        if b < a:
            a, b = b, a
        window = self.rms[a : b + 1]
        if len(window) == 0:
            return (low_s + high_s) / 2.0

        lowest = float(window.min())
        # Frames within a hair of the minimum count as equally quiet.
        close = np.flatnonzero(window <= lowest + 1e-6)
        midpoint = (len(window) - 1) / 2.0
        chosen = int(close[np.argmin(np.abs(close - midpoint))])

        t = self.offset_s + (a + chosen) * self.hop_s
        return min(max(t, low_s), high_s)

    def levels_between(self, low_s: float, high_s: float, n: int) -> list[float]:
        """`n` loudness readings spanning [low_s, high_s], scaled 0..1.

        For drawing. Each reading is the loudest frame in its slice, not the
        mean: a waveform built from means looks like a flat sausage and hides
        exactly what the eye is looking for, which is where the speech stops.
        """
        n = max(1, min(int(n), 4000))
        if len(self.rms) == 0 or high_s <= low_s:
            return [0.0] * n
        step = (high_s - low_s) / n
        peak = 0.0
        out: list[float] = []
        for i in range(n):
            a = self._frame(low_s + i * step)
            b = self._frame(low_s + (i + 1) * step)
            if b < a:
                a, b = b, a
            window = self.rms[a : b + 1]
            v = float(window.max()) if len(window) else 0.0
            peak = max(peak, v)
            out.append(v)
        # Scaled against this window, not the episode: a quiet passage should
        # still show its own shape, since the point is to see where the gap is.
        return [v / peak for v in out] if peak > 0 else out

    def level_at(self, t: float) -> float:
        if len(self.rms) == 0:
            return 0.0
        return float(self.rms[self._frame(t)])

    # -- persistence -----------------------------------------------------
    #
    # Cached to disk so the UI can recompute the edit plan on every keystroke
    # without re-decoding the audio. For a 70-minute episode this is about
    # 3 MB, against roughly 1.6 GB for the decoded samples.

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path, rms=self.rms, hop_s=np.float64(self.hop_s), offset_s=np.float64(self.offset_s)
        )

    @classmethod
    def load(cls, path: str | Path) -> "Envelope":
        with np.load(str(path)) as data:
            return cls(
                rms=data["rms"],
                hop_s=float(data["hop_s"]),
                offset_s=float(data["offset_s"]),
            )


class EnvelopeBuilder:
    """Accumulates an `Envelope` from audio arriving in order.

    The maths is the one `Envelope.from_samples` always used -- a windowed mean
    square from a cumulative sum of squares, O(n) overall -- but computed in
    fixed batches of `FRAME_BATCH` frames rather than over the whole file at
    once. Fixed batches are what make the result independent of the chunk sizes
    the audio happens to arrive in: a file read in 64k-frame pieces and the same
    file handed over as one array give identical envelopes. (Shorter cumulative
    sums are also a little more accurate than one running the length of an
    episode.)

    Only a window's worth of audio is kept alive between pushes.
    """

    def __init__(self, sample_rate: int, hop_ms: float = HOP_MS, window_ms: float = WINDOW_MS):
        self.sample_rate = sample_rate
        self.hop = max(1, int(round(sample_rate * hop_ms / 1000.0)))
        self.window = max(self.hop, int(round(sample_rate * window_ms / 1000.0)))
        self.half = self.window // 2

        self._buf = np.empty(0, dtype=np.float64)
        self._base = 0        # absolute sample index of _buf[0]
        self._next_frame = 0  # next frame index to emit
        self._n = 0           # samples pushed so far
        self._out: list[np.ndarray] = []

    # -- input -----------------------------------------------------------

    def push(self, samples: np.ndarray) -> None:
        """Add the next samples. Mono or multi-channel; channels are averaged."""
        if len(samples) == 0:
            return
        mono = samples.mean(axis=1) if samples.ndim == 2 else samples
        self._buf = np.concatenate((self._buf, mono.astype(np.float64, copy=False)))
        self._n += len(mono)

        while self._ready(FRAME_BATCH):
            self._emit(FRAME_BATCH, clip_to=None)
        self._trim()

    def finish(self) -> Envelope:
        """Emit whatever frames are left, including the partial last window."""
        total = max(1, self._n)
        while self._next_frame * self.hop < total:
            n_left = -(-(total - self._next_frame * self.hop) // self.hop)  # ceil
            self._emit(min(FRAME_BATCH, n_left), clip_to=self._n)
            self._trim()
        rms = np.concatenate(self._out) if self._out else np.empty(0, dtype=np.float32)
        return Envelope(rms=rms.astype(np.float32), hop_s=self.hop / self.sample_rate)

    # -- internals -------------------------------------------------------

    def _ready(self, n_frames: int) -> bool:
        """True once the samples the next `n_frames` frames need have arrived."""
        last_start = (self._next_frame + n_frames - 1) * self.hop
        return self._base + len(self._buf) >= last_start + self.half

    def _emit(self, n_frames: int, clip_to: int | None) -> None:
        starts = (self._next_frame + np.arange(n_frames)) * self.hop
        upper = clip_to if clip_to is not None else self._base + len(self._buf)
        lo = np.clip(starts - self.half, 0, upper)
        hi = np.clip(starts + self.half, 0, upper)

        first, last = int(lo[0]), int(hi[-1])
        seg = self._buf[first - self._base : last - self._base]
        cs = np.concatenate(([0.0], np.cumsum(seg * seg)))

        counts = np.maximum(hi - lo, 1)
        ms = (cs[hi - first] - cs[lo - first]) / counts
        self._out.append(np.sqrt(np.maximum(ms, 0.0)).astype(np.float32))
        self._next_frame += n_frames

    def _trim(self) -> None:
        """Drop audio no later frame can reach."""
        keep_from = max(0, self._next_frame * self.hop - self.half)
        if keep_from > self._base:
            self._buf = self._buf[keep_from - self._base :]
            self._base = keep_from
