"""The finished episode as a list of clips, in the order they are heard.

Until now the output was "the original file, minus some spans". That is what
`cutpoints.plan_removals` produces and what `splice.render_stream` plays back,
and it is still the whole story for an episode nobody has added anything to.

An intro or an ad break breaks that assumption: the output is no longer a
subset of one recording, it is a sequence drawn from several. So this module
exists to say what that sequence is, in one place, and nothing downstream has
to know how it was arrived at.

Two rules decide everything here:

* **The episode's own clips come out of `plan_removals` untouched.** An
  episode with no inserts yields exactly the keep regions it always did, in
  the same order, so it renders sample for sample as it did before. That is
  worth more than any tidiness: it means adding this feature cannot change
  the sound of an edit somebody already approved.

* **An insert is anchored to a word, so it is placed in episode time, not in
  finished time.** Where it lands in the finished episode is a result, never
  an input -- otherwise cutting a minute from the first half would silently
  slide the ad a minute earlier.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from .cutpoints import Interval, SpliceConfig, plan_removals
from .edl import Cut, EDL, Insert
from .transcript import Transcript

EPISODE = "episode"
INSERT = "insert"


@dataclass(frozen=True)
class Clip:
    """One run of audio from one file, played whole, in order.

    `start`/`end` are times inside `path`, not inside the finished episode.
    `at` is where it begins in the finished episode, which is derived.
    """

    kind: str                 # EPISODE or INSERT
    path: Path
    start: float
    end: float
    at: float = 0.0           # when it begins in the finished episode
    label: str = ""
    insert_id: str = ""
    gain_db: float = 0.0

    @property
    def length(self) -> float:
        return max(0.0, self.end - self.start)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "start": self.start, "end": self.end,
            "at": self.at, "length": self.length, "label": self.label,
            "insert_id": self.insert_id, "gain_db": self.gain_db,
            "file": self.path.name,
        }


def anchor_time(insert: Insert, transcript: Transcript) -> float:
    """Where in the ORIGINAL episode this insert sits.

    In front of its word, so it is heard before that word is spoken. An
    anchor of -1, or a word that no longer exists, means the very end: that
    is where an outro goes, and it is also the safe answer for an anchor the
    transcript can no longer place.
    """
    if insert.before_word_id < 0:
        return transcript.duration
    if not transcript.has_word(insert.before_word_id):
        return transcript.duration
    return transcript.words[transcript.position(insert.before_word_id)].start


def split_at(regions: Sequence[Interval], t: float) -> int:
    """How many whole regions end at or before `t`, splitting one if needed.

    Returns the index to insert at. Regions are not mutated; `build` does the
    splitting, because it is the only caller that knows what to do with the
    halves.
    """
    for i, r in enumerate(regions):
        if t <= r.start:
            return i
        if t < r.end:
            return i
    return len(regions)


def build(
    transcript: Transcript,
    edl: EDL,
    cfg: SpliceConfig,
    envelope=None,
    *,
    episode_path: Path | None = None,
    media_dir: Path | None = None,
) -> tuple[list[Clip], list[tuple[Cut, str]]]:
    """The finished episode, clip by clip, plus any cuts that could not be made."""
    removals, keeps, skipped = plan_removals(edl.cuts, transcript, cfg, envelope)
    src = Path(episode_path or transcript.audio_path)

    live = [i for i in edl.inserts if i.enabled and i.length > 0]
    # Sorted by where they sit in the episode, with ties broken by the order
    # they were added -- two ads anchored to the same word keep their order.
    order = {ins.id: n for n, ins in enumerate(edl.inserts)}
    placed = sorted(live, key=lambda i: (anchor_time(i, transcript), order[i.id]))

    out: list[Clip] = []
    pending = list(placed)
    for region in keeps:
        start = region.start
        while pending and anchor_time(pending[0], transcript) <= start:
            out.append(_insert_clip(pending.pop(0), media_dir))
        # An insert anchored inside this region splits it in two.
        while pending and anchor_time(pending[0], transcript) < region.end:
            at = anchor_time(pending[0], transcript)
            if at > start:
                out.append(Clip(EPISODE, src, start, at))
                start = at
            out.append(_insert_clip(pending.pop(0), media_dir))
        if region.end > start:
            out.append(Clip(EPISODE, src, start, region.end))
    for leftover in pending:        # anchored past the last kept word
        out.append(_insert_clip(leftover, media_dir))

    # Where each clip lands in the finished episode. Derived last, from the
    # lengths, so it cannot disagree with them.
    at = 0.0
    timed: list[Clip] = []
    for clip in out:
        timed.append(Clip(clip.kind, clip.path, clip.start, clip.end, at,
                          clip.label, clip.insert_id, clip.gain_db))
        at += clip.length
    return timed, skipped


def _insert_clip(ins: Insert, media_dir: Path | None) -> Clip:
    path = (media_dir / ins.file) if media_dir else Path(ins.file)
    return Clip(INSERT, path, ins.trim_start, ins.trim_end,
                label=ins.label, insert_id=ins.id, gain_db=ins.gain_db)


def total_length(clips: Iterable[Clip]) -> float:
    return sum(c.length for c in clips)


def runs(clips: Sequence[Clip]) -> list[list[Clip]]:
    """Consecutive clips from the same file, grouped.

    The renderer treats a run as one piece of work: inside a run the joins
    are splices in a single recording and get the crossfade that hides them,
    while between runs the join is a deliberate edit between two different
    recordings and gets a short fade instead.
    """
    out: list[list[Clip]] = []
    for clip in clips:
        if out and out[-1][0].path == clip.path and out[-1][0].kind == clip.kind:
            out[-1].append(clip)
        else:
            out.append([clip])
    return out
