"""Render kept regions into one continuous signal, with crossfaded joins.

The crossfade is built out of the audio we are throwing away, not out of the
audio we are keeping. At a join between region A and region B:

    ... A (kept, untouched) | bridge | B (kept, untouched) ...

where the bridge is the `crossfade_ms` immediately after A faded out, summed
with the `crossfade_ms` immediately before B faded in. Both of those live
inside the removed span, so every sample we meant to keep survives verbatim
and there is still a continuous fade across the seam -- no click, no clipped
syllable. Because the cut points were snapped into silence first, the bridge is
near-silent in practice.

The cost is that each join adds one crossfade's length to the output, which
cutpoints.edited_duration accounts for.

There are two renderers below and they agree sample for sample. `render` works
on an array that is already in memory, which is what the preview and the join
montage want. `render_stream` does the same arithmetic in a single forward pass
over the file, straight into the encoder, which is what a full export wants:
see podcut/pcm.py for why.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from .cutpoints import Interval, SpliceConfig
from .pcm import CHUNK_FRAMES, PcmReader, PcmWriter


def _equal_power_ramps(n: int) -> tuple[np.ndarray, np.ndarray]:
    """Fade-out and fade-in curves whose squares sum to 1 at every point.

    Equal power, not equal amplitude: a linear crossfade dips ~3 dB in the
    middle, which is audible as a dropout on speech.
    """
    t = (np.arange(n, dtype=np.float32) + 0.5) / n
    fade_out = np.sqrt(1.0 - t, dtype=np.float32)
    fade_in = np.sqrt(t, dtype=np.float32)
    return fade_out, fade_in


def _slice_samples(samples: np.ndarray, start: int, end: int) -> np.ndarray:
    start = max(0, min(start, len(samples)))
    end = max(start, min(end, len(samples)))
    return samples[start:end]


def _shape(ramp: np.ndarray, samples: np.ndarray) -> np.ndarray:
    """Broadcast a mono ramp across however many channels the audio has."""
    if samples.ndim == 2:
        return ramp[:, None]
    return ramp


def render(
    samples: np.ndarray,
    sample_rate: int,
    regions: Sequence[Interval],
    cfg: SpliceConfig,
) -> np.ndarray:
    """Concatenate `regions` of `samples` with a crossfaded bridge at each join."""
    if not regions:
        return samples[:0]

    xfade = int(round(cfg.crossfade_s * sample_rate))
    pieces: list[np.ndarray] = []

    for i, region in enumerate(regions):
        a = int(round(region.start * sample_rate))
        b = int(round(region.end * sample_rate))
        pieces.append(_slice_samples(samples, a, b))

        if i + 1 >= len(regions):
            continue

        nxt = regions[i + 1]
        gap_start = b
        gap_end = int(round(nxt.start * sample_rate))
        gap = max(0, gap_end - gap_start)

        if xfade <= 0 or gap <= 1:
            continue  # nothing removed here, or crossfade disabled: butt join

        # Prefer taking the whole crossfade from discarded material on each
        # side. If the removed span is shorter than two crossfades, split it.
        n = min(xfade, gap // 2)
        if n < 1:
            continue

        tail = _slice_samples(samples, gap_start, gap_start + n)
        head = _slice_samples(samples, gap_end - n, gap_end)
        n = min(len(tail), len(head))
        if n < 1:
            continue
        tail, head = tail[:n], head[:n]

        fade_out, fade_in = _equal_power_ramps(n)
        bridge = tail * _shape(fade_out, tail) + head * _shape(fade_in, head)
        pieces.append(bridge.astype(samples.dtype, copy=False))

    kept = [p for p in pieces if len(p)]
    # Everything can be empty: regions that start past the end of the file
    # clamp to nothing, and np.concatenate refuses an empty list.
    return np.concatenate(kept) if kept else samples[:0]


def _check_forward(regions: Sequence[Interval]) -> None:
    """A streaming pass can only go forwards, so the regions must be in order.

    `cutpoints.plan_removals` always returns them sorted and non-overlapping.
    Anything else is a programming error, not something to paper over: a
    silently reordered edit would ship the wrong audio.
    """
    for earlier, later in zip(regions, regions[1:]):
        if later.start < earlier.end:
            raise ValueError(
                "regions must be sorted and non-overlapping to render in one pass "
                f"({earlier} then {later})"
            )


def render_stream(
    src_path: str | Path,
    sink,
    regions: Sequence[Interval],
    cfg: SpliceConfig,
    *,
    sample_rate: int,
    channels: int,
    chunk_frames: int = CHUNK_FRAMES,
    progress: Callable[[float], None] | None = None,
) -> int:
    """Render `regions` of `src_path` into `sink`, a chunk at a time.

    Same output as `render`, sample for sample -- the join arithmetic below is
    the same arithmetic, just reading forwards instead of indexing. `sink` is
    anything with a `write(samples)` method; in practice a `PcmSink` wrapping
    the encoder. Returns the number of frames written.
    """
    _check_forward(regions)
    xfade = int(round(cfg.crossfade_s * sample_rate))
    expected = max(1, sum(int(round(r.end * sample_rate)) - int(round(r.start * sample_rate))
                          for r in regions))
    written = 0

    with PcmReader(src_path, sample_rate, channels) as src:
        for i, region in enumerate(regions):
            a = max(0, int(round(region.start * sample_rate)))
            b = max(a, int(round(region.end * sample_rate)))

            src.seek_to(a)
            remaining = b - a
            while remaining > 0:
                chunk = src.read(min(chunk_frames, remaining))
                if len(chunk) == 0:
                    break  # end of file: the same clamp the in-memory slice does
                sink.write(chunk)
                written += len(chunk)
                remaining -= len(chunk)
                if progress:
                    progress(min(1.0, written / expected))

            if i + 1 >= len(regions):
                continue

            gap_end = int(round(regions[i + 1].start * sample_rate))
            gap = max(0, gap_end - b)
            if xfade <= 0 or gap <= 1:
                continue  # nothing removed here, or crossfade disabled: butt join

            n = min(xfade, gap // 2)
            if n < 1:
                continue

            # Both halves of the bridge come out of the removed span, in the
            # order the stream hands them over: the tail right after the cut,
            # then the head right before the next region.
            tail = src.read(n)
            src.seek_to(gap_end - n)
            head = src.read(n)
            n = min(len(tail), len(head))
            if n < 1:
                continue
            tail, head = tail[:n], head[:n]

            fade_out, fade_in = _equal_power_ramps(n)
            bridge = tail * _shape(fade_out, tail) + head * _shape(fade_in, head)
            sink.write(bridge.astype(np.float32, copy=False))
            written += n

        if progress:
            progress(1.0)
        return written


def render_to_wav(
    src_path: str | Path,
    out_path: str | Path,
    regions: Sequence[Interval],
    cfg: SpliceConfig,
    *,
    sample_rate: int,
    channels: int,
    chunk_frames: int = CHUNK_FRAMES,
    progress: Callable[[float], None] | None = None,
) -> int:
    """`render_stream` into a 24-bit WAV. Used by the self-test and by tests."""
    with PcmWriter(out_path, sample_rate, channels) as out:
        return render_stream(
            src_path, out, regions, cfg,
            sample_rate=sample_rate, channels=channels,
            chunk_frames=chunk_frames, progress=progress,
        )


def join_times(regions: Sequence[Interval], cfg: SpliceConfig) -> list[float]:
    """Where each join lands on the OUTPUT timeline.

    Used to export a montage of the seams for blind listening (PRD section 11,
    "95% of joins inaudible").
    """
    times: list[float] = []
    cursor = 0.0
    for i, region in enumerate(regions[:-1]):
        cursor += region.duration
        times.append(cursor)
        cursor += cfg.crossfade_s
    return times


def montage(
    rendered: np.ndarray,
    sample_rate: int,
    joins: Sequence[float],
    context_s: float = 1.5,
    beep_hz: float = 880.0,
    beep_s: float = 0.12,
    gap_s: float = 0.35,
    clip_fade_s: float = 0.04,
) -> np.ndarray:
    """The few seconds around every join, for blind listening."""
    if len(rendered) == 0 or not joins:
        return rendered[:0]

    clips = [
        _slice_samples(
            rendered,
            int(round((j - context_s) * sample_rate)),
            int(round((j + context_s) * sample_rate)),
        ).copy()
        for j in joins
    ]
    channels = rendered.shape[1] if rendered.ndim == 2 else 1
    return assemble_montage(
        clips, sample_rate, channels,
        beep_hz=beep_hz, beep_s=beep_s, gap_s=gap_s, clip_fade_s=clip_fade_s,
    )


def montage_from_file(
    path: str | Path,
    sample_rate: int,
    channels: int,
    joins: Sequence[float],
    context_s: float = 1.5,
    beep_hz: float = 880.0,
    beep_s: float = 0.12,
    gap_s: float = 0.35,
    clip_fade_s: float = 0.04,
) -> np.ndarray:
    """Same montage, but reading each clip out of a rendered file.

    Only a few seconds per join are ever in memory, so the acceptance test does
    not need the whole episode decoded just to inspect the seams.
    """
    from .audio import decode_window

    if not joins:
        return np.zeros((0, channels) if channels > 1 else 0, dtype=np.float32)
    clips = [
        decode_window(path, j - context_s, j + context_s)[0]
        for j in joins
    ]
    return assemble_montage(
        clips, sample_rate, channels,
        beep_hz=beep_hz, beep_s=beep_s, gap_s=gap_s, clip_fade_s=clip_fade_s,
    )


def assemble_montage(
    clips: Sequence[np.ndarray],
    sample_rate: int,
    channels: int,
    *,
    beep_hz: float = 880.0,
    beep_s: float = 0.12,
    gap_s: float = 0.35,
    clip_fade_s: float = 0.04,
) -> np.ndarray:
    """Stitch per-join clips into one file, for blind listening.

    Structure per join:

        silence | beep | silence | faded-in speech ... JOIN ... speech faded-out

    The fades and the silence either side of the beep are not decoration. This
    file is the acceptance test, so it must not introduce artefacts of its own:
    each clip is sliced at an arbitrary point in the middle of a word, and
    butting a beep straight against that truncation sounds exactly like a bad
    edit. A listener then cannot tell the montage's own clip edges from the
    splices they are supposed to be judging.

    So: every clip fades in and out over `clip_fade_s`, and the beep is
    separated from speech by `gap_s` of silence on both sides. Anything you can
    hear at the centre of a clip is a real join.
    """
    empty = np.zeros((0, channels) if channels > 1 else 0, dtype=np.float32)

    def mono_to_shape(x: np.ndarray) -> np.ndarray:
        return np.repeat(x[:, None], channels, axis=1) if channels > 1 else x

    # Beep, tapered at both ends so it does not click.
    n_beep = max(1, int(sample_rate * beep_s))
    tt = np.arange(n_beep, dtype=np.float32) / sample_rate
    tone = (0.10 * np.sin(2 * np.pi * beep_hz * tt)).astype(np.float32)
    taper = int(sample_rate * 0.012)
    if taper > 0 and n_beep > 2 * taper:
        ramp = np.ones(n_beep, dtype=np.float32)
        edge = np.linspace(0.0, 1.0, taper, dtype=np.float32)
        ramp[:taper] = edge
        ramp[-taper:] = edge[::-1]
        tone *= ramp
    beep = mono_to_shape(tone)

    gap = mono_to_shape(np.zeros(max(1, int(sample_rate * gap_s)), dtype=np.float32))

    n_fade = max(1, int(sample_rate * clip_fade_s))
    # Raised cosine: smoother than linear, no click at either end.
    fade_in = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n_fade))).astype(np.float32)

    pieces: list[np.ndarray] = []
    for clip in clips:
        if len(clip) < 2 * n_fade + 2:
            continue
        clip = np.array(clip, dtype=np.float32, copy=True)
        clip[:n_fade] *= _shape(fade_in, clip[:n_fade])
        clip[-n_fade:] *= _shape(fade_in[::-1].copy(), clip[-n_fade:])
        pieces += [gap, beep, gap, clip]

    if not pieces:
        return empty
    pieces.append(gap)
    return np.concatenate(pieces)


# ---------------------------------------------------------------------------
# A timeline: several recordings, in order
# ---------------------------------------------------------------------------
#
# Everything above renders spans of ONE file. An intro or an ad break means
# the output is drawn from several, so the two kinds of join stop being the
# same thing:
#
#   * inside one recording, a join is a splice we are trying to HIDE -- the
#     crossfade above borrows its bridge from the material being removed,
#     which is why it is inaudible.
#   * between two recordings there is no shared material to borrow, and the
#     join is not meant to be hidden anyway: an ad starting is supposed to
#     sound like an ad starting. It gets a short fade so it does not click.
#
# A timeline with no inserts is one run of one file, so it takes the path
# above unchanged and renders sample for sample as it always did. That is
# deliberate: adding this cannot change an edit somebody already signed off.

SOURCE_FADE_S = 0.03


class _EdgeFader:
    """Fades the first and last moments of a run, and applies its gain.

    Holds back the final `n_out` frames so there is something left to fade
    out when the run ends -- a fade cannot be applied to audio already
    written. `flush()` releases them.
    """

    def __init__(self, sink, n_in: int = 0, n_out: int = 0, gain: float = 1.0):
        self.sink, self.n_in, self.n_out, self.gain = sink, n_in, n_out, gain
        self._seen = 0
        self._held: list[np.ndarray] = []
        self._held_frames = 0

    def write(self, samples: np.ndarray) -> None:
        if len(samples) == 0:
            return
        if self.gain != 1.0:
            samples = samples * self.gain
        if self._seen < self.n_in:
            samples = samples.copy()
            take = min(len(samples), self.n_in - self._seen)
            ramp = np.sqrt(
                (np.arange(self._seen, self._seen + take, dtype=np.float32) + 0.5)
                / self.n_in
            )
            samples[:take] = samples[:take] * _shape(ramp, samples[:take])
        self._seen += len(samples)

        if self.n_out <= 0:
            self.sink.write(samples.astype(np.float32, copy=False))
            return
        # Keep the tail back; write everything beyond it.
        self._held.append(samples)
        self._held_frames += len(samples)
        while self._held_frames - len(self._held[0]) >= self.n_out:
            out = self._held.pop(0)
            self._held_frames -= len(out)
            self.sink.write(out.astype(np.float32, copy=False))

    def flush(self) -> None:
        if not self._held:
            return
        tail = np.concatenate(self._held) if len(self._held) > 1 else self._held[0]
        self._held, self._held_frames = [], 0
        n = min(self.n_out, len(tail))
        if n > 0:
            tail = tail.copy()
            ramp = np.sqrt(
                (np.arange(n, 0, -1, dtype=np.float32) - 0.5) / n
            )
            tail[-n:] = tail[-n:] * _shape(ramp, tail[-n:])
        self.sink.write(tail.astype(np.float32, copy=False))


def render_timeline(
    clips,
    sink,
    cfg: SpliceConfig,
    *,
    sample_rate: int,
    channels: int,
    chunk_frames: int = CHUNK_FRAMES,
    progress: Callable[[float], None] | None = None,
) -> int:
    """Render a list of `timeline.Clip` into `sink`. Returns frames written."""
    from .timeline import runs

    groups = runs(list(clips))
    if not groups:
        return 0

    total = sum(c.length for g in groups for c in g) or 1.0
    fade = max(0, int(round(SOURCE_FADE_S * sample_rate)))
    done = 0.0
    written = 0

    for i, group in enumerate(groups):
        regions = [Interval(c.start, c.end) for c in group]
        gain = 10.0 ** (group[0].gain_db / 20.0) if group[0].gain_db else 1.0
        fader = _EdgeFader(
            sink,
            n_in=fade if i > 0 else 0,
            n_out=fade if i + 1 < len(groups) else 0,
            gain=gain,
        )
        span = sum(r.end - r.start for r in regions)

        def report(frac: float, _done=done, _span=span) -> None:
            if progress:
                progress(min(1.0, (_done + _span * frac) / total))

        written += render_stream(
            group[0].path, fader, regions, cfg,
            sample_rate=sample_rate, channels=channels,
            chunk_frames=chunk_frames, progress=report if progress else None,
        )
        fader.flush()
        done += span

    if progress:
        progress(1.0)
    return written
