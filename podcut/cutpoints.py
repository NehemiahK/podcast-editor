"""EDL (word ranges) -> audio cut points (seconds).

This is the part that decides whether an edit is inaudible, so it is pure
arithmetic with no I/O and it is the most heavily tested module in the project.

The pipeline for one cut:

    1. Find the last kept word before it and the first kept word after it.
       Those two timestamps bound everything that follows: we never move a cut
       point outside them, so a cut can never clip a word we are keeping.
    2. Pad inwards: keep `tail_ms` of audio after the last kept word and
       `lead_in_ms` before the next kept word. Whisper's word-end timestamps
       land slightly early and its word-start timestamps slightly late, so this
       padding is what saves the final consonant and the breath before the next
       word.
    3. Snap both cut points to the quietest moment within `snap_window_ms`,
       clamped to the bounds from step 1, so the join lands in silence instead
       of mid-vowel.
    4. The renderer crossfades over the join (podcut/splice.py).

Silence trimming is handled here too, as time intervals rather than word
ranges, so word cuts and pause shortening come out as one merged list for the
renderer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from .edl import Cut, hand_trimmed
from .transcript import Transcript


@dataclass(frozen=True)
class Interval:
    """A span of the original timeline, in seconds."""

    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError(f"interval ends before it starts: {self.start} > {self.end}")


@dataclass(frozen=True)
class SpliceConfig:
    """Section 9 of the PRD, in one place. Tune milestone 1 by changing these."""

    # Padding, in milliseconds.
    lead_in_ms: float = 40.0   # keep this much before the next kept word
    tail_ms: float = 60.0      # keep this much after the last kept word

    # How far a cut point may slide to find a quiet moment.
    #
    # The PRD specifies +-80ms. Measured on a real 10-minute episode, that is
    # too narrow: 22% of cut points wanted to move further than allowed, and
    # one join in 18 exceeded any sample step present in the source. At +-250ms
    # no join did, and the cut points landed markedly quieter. In fluent speech
    # there is often no silence within 80ms of a word boundary. Bounded by the
    # neighbouring kept words either way, so a wider window can never clip
    # speech -- see cut_bounds().
    snap_window_ms: float = 250.0

    # Equal-power crossfade at every join.
    crossfade_ms: float = 15.0

    # A cut smaller than this is not worth making; it would be all crossfade.
    min_cut_ms: float = 20.0

    # Silence trimming: any pause longer than max_pause_s becomes target_pause_s.
    trim_silence: bool = True
    max_pause_s: float = 1.2
    target_pause_s: float = 0.7

    # Head and tail of the episode, where "pause" means dead air before the
    # first word and after the last.
    trim_edges: bool = True
    max_edge_silence_s: float = 0.5

    @property
    def lead_in_s(self) -> float:
        return self.lead_in_ms / 1000.0

    @property
    def tail_s(self) -> float:
        return self.tail_ms / 1000.0

    @property
    def snap_window_s(self) -> float:
        return self.snap_window_ms / 1000.0

    @property
    def crossfade_s(self) -> float:
        return self.crossfade_ms / 1000.0

    @property
    def min_cut_s(self) -> float:
        return self.min_cut_ms / 1000.0


# ---------------------------------------------------------------------------
# Word cuts -> intervals
# ---------------------------------------------------------------------------


def cut_bounds(cut: Cut, transcript: Transcript) -> tuple[float, float]:
    """The hard limits for one cut: (end of previous kept word, start of next).

    Outside this range lies audio we are keeping, so no amount of padding or
    snapping may cross it. At the very start or end of the episode the bound is
    the file boundary.
    """
    first = transcript.position(cut.start_word_id)
    last = transcript.position(cut.end_word_id)

    low = transcript.word_at_position(first - 1).end if first > 0 else 0.0
    high = (
        transcript.word_at_position(last + 1).start
        if last + 1 < transcript.n_words
        else transcript.duration
    )
    return low, high


def cut_speech(cut: Cut, transcript: Transcript) -> tuple[float, float]:
    """The audio the cut is actually about: first word's start to last word's end.

    `cut_bounds` gives the room a cut may use; this gives what has to go. The
    two are different whenever there is a pause beside the words being removed,
    which is most of the time.
    """
    first = transcript.position(cut.start_word_id)
    last = transcript.position(cut.end_word_id)
    return (
        transcript.word_at_position(first).start,
        transcript.word_at_position(last).end,
    )


def pad_interval(low: float, high: float, cfg: SpliceConfig) -> Interval | None:
    """Apply tail/lead-in padding inside the bounds. None if nothing is left."""
    start = low + cfg.tail_s
    end = high - cfg.lead_in_s

    if end - start < cfg.min_cut_s:
        # The gap is too tight to pad symmetrically. Give whatever room there is
        # to the two words we are keeping, proportionally, and cut the middle.
        total_pad = cfg.tail_s + cfg.lead_in_s
        available = high - low - cfg.min_cut_s
        if available <= 0:
            return None
        scale = min(1.0, available / total_pad) if total_pad > 0 else 0.0
        start = low + cfg.tail_s * scale
        end = high - cfg.lead_in_s * scale
        if end - start < cfg.min_cut_s:
            return None

    return Interval(start, end)


def snap_to_quiet(
    point: float,
    low: float,
    high: float,
    envelope: "Envelope | None",
    window_s: float,
) -> float:
    """Move `point` to the quietest moment within +/-window_s, inside [low, high].

    With no envelope (no audio loaded, as in unit tests) the point is only
    clamped. Clamping still matters: it is what guarantees we never cross into a
    kept word.
    """
    point = min(max(point, low), high)
    if envelope is None or window_s <= 0:
        return point

    search_low = max(low, point - window_s)
    search_high = min(high, point + window_s)
    if search_high <= search_low:
        return point
    return envelope.quietest_between(search_low, search_high)


def edges_for(
    cut: Cut,
    transcript: Transcript,
    cfg: SpliceConfig,
    envelope: "Envelope | None" = None,
    *,
    by_hand: bool = True,
) -> tuple[float, float] | str:
    """Where one cut starts and ends in the audio, or why it cannot be made.

    `by_hand=False` ignores any edge he has placed and answers where the
    automatic maths would put it. That is what the trim panel shows him as
    "automatic", and what "back to automatic" restores.
    """
    low, high = cut_bounds(cut, transcript)
    padded = pad_interval(low, high, cfg)
    if padded is None:
        return f"gap of {(high - low) * 1000:.0f}ms is too small to cut"

    # Each boundary may only move outwards, into the pause on its own side.
    # Letting the start search the whole cut looks reasonable and is not: a
    # short word fits entirely inside the +/-250ms window, so the quietest
    # moment near the start of the cut is the silence AFTER the word, and
    # the start snaps past the very thing being removed. On a real episode
    # that left "what?" untouched (word 20.16-20.48, removal 20.47-20.63)
    # while the review screen showed it struck through.
    speech_start, speech_end = cut_speech(cut, transcript)
    start_ceiling = max(low, min(padded.start, speech_start))
    end_floor = min(high, max(padded.end, speech_end))
    start = snap_to_quiet(padded.start, low, start_ceiling, envelope, cfg.snap_window_s)
    end = snap_to_quiet(padded.end, max(start, end_floor), high, envelope, cfg.snap_window_s)

    # An edge he placed by hand wins outright. No padding, no snapping: both
    # exist to guess where he would have put it, and he has now said. Clamped
    # only to the episode, deliberately -- the whole reason to drag an edge is
    # that the clean join lies inside the neighbouring word, so the usual
    # "never cross into a kept word" bound is the thing being overridden. How
    # far it may travel is bounded by the panel he drags it in.
    manual = by_hand and hand_trimmed(cut)
    if manual:
        if cut.start_at is not None:
            start = min(max(cut.start_at, 0.0), transcript.duration)
        if cut.end_at is not None:
            end = min(max(cut.end_at, 0.0), transcript.duration)
        if end < start:
            start, end = end, start

    if end - start < cfg.min_cut_s and not manual:
        # Snapping moved the two points towards each other until almost
        # nothing was left. Prefer a cut at a slightly louder point over no
        # cut at all: a skipped cut means the exported audio disagrees with
        # what the EDL -- and the review screen -- says is being removed.
        # Without this, a WIDER snap window would skip MORE cuts, which is
        # backwards.
        start, end = padded.start, padded.end

    if end - start < cfg.min_cut_s:
        return f"only {(end - start) * 1000:.0f}ms available between the kept words"
    return start, end


def cuts_to_intervals(
    cuts: Iterable[Cut],
    transcript: Transcript,
    cfg: SpliceConfig,
    envelope: "Envelope | None" = None,
) -> tuple[list[Interval], list[tuple[Cut, str]]]:
    """Convert enabled cuts into audio intervals to remove.

    Returns (intervals, skipped) where `skipped` pairs each dropped cut with the
    reason, so the CLI can say "3 cuts were too short to make" rather than
    quietly producing different audio than the EDL describes.

    Overlapping cuts must already be merged (podcut.edl.merge_overlapping).
    """
    from .edl import merge_overlapping

    enabled = [c for c in cuts if c.enabled]
    merged = merge_overlapping(enabled, transcript)

    intervals: list[Interval] = []
    skipped: list[tuple[Cut, str]] = []

    for cut in merged:
        made = edges_for(cut, transcript, cfg, envelope)
        if isinstance(made, str):
            skipped.append((cut, made))
            continue
        intervals.append(Interval(*made))

    return merge_intervals(intervals), skipped


# ---------------------------------------------------------------------------
# Silence trimming
# ---------------------------------------------------------------------------


def silence_trims(
    transcript: Transcript,
    cfg: SpliceConfig,
    envelope: "Envelope | None" = None,
) -> list[Interval]:
    """Intervals that shorten over-long pauses, rather than removing them.

    A 4-second pause becomes `target_pause_s`, by removing the middle of it.
    Taking it from the middle leaves the breath at the end of one sentence and
    the breath before the next untouched, which is what makes it sound like a
    pause rather than an edit.

    The endpoints are snapped into the quietest part of the pause, exactly as
    word cuts are. A "pause" in real speech is not silent -- it holds breath,
    room tone and the tail of the previous word -- so an unsnapped trim can
    splice straight through a breath. Measuring a real episode showed those
    joins were the worst in the file, well above any word cut.
    """
    if not cfg.trim_silence or not transcript.words:
        return []

    out: list[Interval] = []

    # (gap_start, gap_end, trim_above, trim_down_to)
    gaps: list[tuple[float, float, float, float]] = [
        (a.end, b.start, cfg.max_pause_s, cfg.target_pause_s)
        for a, b in zip(transcript.words, transcript.words[1:])
    ]

    if cfg.trim_edges:
        # Dead air at the head and tail has its own, tighter limit, and is
        # trimmed down to that same limit rather than to the pause target.
        edge = cfg.max_edge_silence_s
        gaps.append((0.0, transcript.words[0].start, edge, edge))
        gaps.append((transcript.words[-1].end, transcript.duration, edge, edge))

    for gap_start, gap_end, trim_above, target in gaps:
        gap = gap_end - gap_start
        if gap <= trim_above or gap <= target:
            continue
        excess = gap - target
        if excess < cfg.min_cut_s:
            continue
        # Remove from the middle of the gap, so the breath at the end of one
        # sentence and the breath before the next both survive.
        centre = gap_start + gap / 2.0
        start = centre - excess / 2.0
        end = centre + excess / 2.0

        # Then snap into the quietest part of the pause, bounded by the pause
        # itself so no speech is ever touched.
        snapped_start = snap_to_quiet(start, gap_start, end, envelope, cfg.snap_window_s)
        snapped_end = snap_to_quiet(end, snapped_start, gap_end, envelope, cfg.snap_window_s)
        if snapped_end - snapped_start >= cfg.min_cut_s:
            start, end = snapped_start, snapped_end

        out.append(Interval(start, end))

    return merge_intervals(out)


# ---------------------------------------------------------------------------
# Interval algebra
# ---------------------------------------------------------------------------


def merge_intervals(intervals: Iterable[Interval], tolerance: float = 1e-6) -> list[Interval]:
    """Sort and fuse overlapping or touching intervals."""
    ordered = sorted(intervals, key=lambda i: (i.start, i.end))
    out: list[Interval] = []
    for iv in ordered:
        if out and iv.start <= out[-1].end + tolerance:
            if iv.end > out[-1].end:
                out[-1] = Interval(out[-1].start, iv.end)
        else:
            out.append(iv)
    return out


def keep_regions(
    removals: Sequence[Interval], duration: float, min_region_s: float = 0.0
) -> list[Interval]:
    """The complement of `removals` over [0, duration]: what we actually play."""
    out: list[Interval] = []
    cursor = 0.0
    for iv in merge_intervals(removals):
        start = max(0.0, min(iv.start, duration))
        end = max(0.0, min(iv.end, duration))
        if start > cursor:
            out.append(Interval(cursor, start))
        cursor = max(cursor, end)
    if cursor < duration:
        out.append(Interval(cursor, duration))
    return [r for r in out if r.duration > min_region_s]


def edited_duration(regions: Sequence[Interval], cfg: SpliceConfig) -> float:
    """Length of the exported file.

    Each join adds one crossfade's worth of bridge audio (see splice.render),
    so this is not simply the sum of the kept regions.
    """
    if not regions:
        return 0.0
    joins = max(0, len(regions) - 1)
    return sum(r.duration for r in regions) + joins * cfg.crossfade_s


def plan_removals(
    cuts: Iterable[Cut],
    transcript: Transcript,
    cfg: SpliceConfig,
    envelope: "Envelope | None" = None,
) -> tuple[list[Interval], list[Interval], list[tuple[Cut, str]]]:
    """Everything the renderer needs: (all removals, keep regions, skipped cuts)."""
    word_removals, skipped = cuts_to_intervals(cuts, transcript, cfg, envelope)
    pause_removals = silence_trims(transcript, cfg, envelope)
    removals = merge_intervals([*word_removals, *pause_removals])
    return removals, keep_regions(removals, transcript.duration), skipped


def removal_breakdown(
    cuts: Iterable[Cut],
    transcript: Transcript,
    cfg: SpliceConfig,
    envelope: "Envelope | None" = None,
) -> dict:
    """How the saved time splits between cuts and pause trimming.

    Silence trimming runs whether or not anything is cut, so a freshly opened
    episode is already shorter than the recording. The UI has to be able to say
    which part of the saving the user asked for and which part is the pause
    trimming, or the numbers look like a bug.

    Overlap is credited to the cuts, so the two figures never double-count.
    """
    word_removals, _ = cuts_to_intervals(cuts, transcript, cfg, envelope)
    pauses = silence_trims(transcript, cfg, envelope)
    cut_only = merge_intervals(list(word_removals))
    both = merge_intervals([*word_removals, *pauses])
    cut_seconds = sum(iv.duration for iv in cut_only)
    return {
        "cut_seconds": cut_seconds,
        "pause_seconds": max(0.0, sum(iv.duration for iv in both) - cut_seconds),
        "n_pauses": len(pauses),
    }


# Imported last to avoid a cycle at module import time; only used for typing
# and at call time.
from .envelope import Envelope  # noqa: E402  (circular-safe: envelope imports nothing from here)
