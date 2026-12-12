"""Edit Decision List: the single source of truth for what gets removed.

A cut is a closed range of word ids, inclusive on both ends. Nothing here
touches audio or time; converting an EDL into audio cut points is
podcut/cutpoints.py's job.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable, Literal

from .transcript import Transcript, widen_to_boundaries

Source = Literal["ai", "user"]
Reason = Literal["filler", "retake", "instruction", "other"]
REASONS: tuple[str, ...] = (
    # the "tidy" pass: single words and stutters
    "filler", "retake", "other",
    # the "regions" pass: whole passages
    "tangent", "digression", "repetition", "dead_end",
    # either pass, when the user's own instructions asked for it
    "instruction",
)

TIDY_REASONS = frozenset({"filler", "retake", "other"})
"""Reasons that come from the word-level pass. See `is_tidy`."""

REGION_REASONS = frozenset({"tangent", "digression", "repetition", "dead_end"})
"""Reasons that come from the passage-level pass."""

MIN_REGION_WORDS = 12
"""A region shorter than this is not a passage, so it is refused.

Not about choppiness -- widening to whole sentences already fixes that, for a
region of any length. This guards against the opposite risk that widening
introduces: a model that names two or three words has almost certainly spotted
a word-level tidy edit, and widening *that* would delete a whole sentence it
never intended to touch. So a small proposal is refused rather than amplified.
The median sentence on the real episode is 12 words, which is where the number
comes from.
"""


def _as_time(value: object) -> float | None:
    """A stored edge time, or None. Anything unreadable means automatic."""
    if value is None:
        return None
    try:
        t = float(value)       # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return t if t == t and t >= 0.0 else None       # t != t catches NaN


def hand_trimmed(cut: "Cut") -> bool:
    """Has either edge been placed by hand?"""
    return cut.start_at is not None or cut.end_at is not None


def is_proposal(cut: "Cut") -> bool:
    """Is this cut still waiting for him to say yes or no?

    The passage pass suggests; it does not cut. A proposal is marked in the
    transcript and costs nothing: it is not in the edit until he says so.
    """
    return cut.proposed


def is_tidy(cut: "Cut") -> bool:
    """Did this cut come from the filler-and-stutter pass?

    Read off the reason rather than stored as its own field, so that every EDL
    written before the two passes existed still loads and still groups right.
    """
    return cut.reason in TIDY_REASONS


@dataclass(frozen=True)
class Cut:
    id: str
    start_word_id: int
    end_word_id: int
    source: Source
    reason: str
    note: str = ""
    enabled: bool = True
    start_at: float | None = None
    end_at: float | None = None
    """Edges placed by hand, in seconds, instead of worked out from the words.

    A cut is a range of words, and the times are normally derived from them --
    padded away from the neighbours and snapped into the nearest silence. That
    is right nearly always and wrong at the edges of a word, where the vowel of
    one word and the consonant of the next are spoken as one sound and no
    choice of boundary is clean. Then the only answer is to let him place the
    edge himself, by ear.

    A hand-placed edge is used as given: no padding, no snapping. Snapping an
    edge he just dragged would move it out from under him, which is the one
    thing a manual control must never do. None on both means it is automatic,
    which is how every cut starts and what "back to automatic" restores.
    """
    proposed: bool = False
    """Suggested, not yet decided. Separate from `enabled` on purpose.

    `enabled` answers "does this come out of the audio". `proposed` answers
    "has he looked at it yet". Collapsing the two would make a suggestion he
    has not seen indistinguishable from one he has read and turned down, and
    the turned-down one would keep asking.
    """

    @staticmethod
    def new(
        start_word_id: int,
        end_word_id: int,
        source: Source,
        reason: str,
        note: str = "",
        enabled: bool = True,
        proposed: bool = False,
        start_at: float | None = None,
        end_at: float | None = None,
    ) -> "Cut":
        return Cut(
            id=uuid.uuid4().hex[:12],
            start_word_id=start_word_id,
            end_word_id=end_word_id,
            source=source,
            reason=reason,
            note=note,
            enabled=enabled,
            proposed=proposed,
            start_at=start_at,
            end_at=end_at,
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "start_word_id": self.start_word_id,
            "end_word_id": self.end_word_id,
            "source": self.source,
            "reason": self.reason,
            "note": self.note,
            "enabled": self.enabled,
            "proposed": self.proposed,
            "start_at": self.start_at,
            "end_at": self.end_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Cut":
        return cls(
            id=d.get("id") or uuid.uuid4().hex[:12],
            start_word_id=int(d["start_word_id"]),
            end_word_id=int(d["end_word_id"]),
            source=d.get("source", "ai"),
            reason=d.get("reason", "other"),
            note=d.get("note", ""),
            enabled=bool(d.get("enabled", True)),
            # Absent in every EDL written before suggestions existed, and those
            # cuts were all decided, so False is the right default.
            proposed=bool(d.get("proposed", False)),
            start_at=_as_time(d.get("start_at")),
            end_at=_as_time(d.get("end_at")),
        )


@dataclass(frozen=True)
class Rejection:
    """A proposed cut that was refused, kept so it can be logged and reviewed."""

    code: str
    detail: str
    cut: dict

    def to_dict(self) -> dict:
        return {"code": self.code, "detail": self.detail, "cut": self.cut}


@dataclass(frozen=True)
class Insert:
    """A piece of audio put into the episode: an intro, an ad, an outro.

    Anchored to a word, not to a time. An ad placed "at 12:04" is in the
    wrong place the moment anything before it is cut, and nothing on screen
    would say so. Anchored in front of a word it stays where it was put --
    between two things somebody actually said -- however much moves around
    it. The timeline shows the time; the anchor is the word.

    `file` is a bare name inside the project's media folder, never a path.
    The audio it names is copied in and made read-only on the way, the same
    promise the original recording gets: nothing here is ever written to.
    """

    id: str
    file: str
    label: str
    #: Goes in front of this word. -1 means the very end of the episode.
    before_word_id: int
    duration: float = 0.0
    #: Trim within the inserted file. None means "to the end of it".
    start_at: float = 0.0
    end_at: float | None = None
    gain_db: float = 0.0
    enabled: bool = True

    @staticmethod
    def new(file: str, label: str, before_word_id: int,
            duration: float = 0.0, **kw) -> "Insert":
        return Insert(id=uuid.uuid4().hex[:12], file=file, label=label,
                      before_word_id=before_word_id, duration=duration, **kw)

    @property
    def trim_start(self) -> float:
        return max(0.0, self.start_at)

    @property
    def trim_end(self) -> float:
        end = self.duration if self.end_at is None else self.end_at
        return max(self.trim_start, min(end, self.duration) if self.duration else end)

    @property
    def length(self) -> float:
        """How much time this adds to the episode."""
        return max(0.0, self.trim_end - self.trim_start)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "file": self.file, "label": self.label,
            "before_word_id": self.before_word_id, "duration": self.duration,
            "start_at": self.start_at, "end_at": self.end_at,
            "gain_db": self.gain_db, "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Insert":
        return cls(
            id=str(d.get("id") or uuid.uuid4().hex[:12]),
            file=str(d.get("file", "")),
            label=str(d.get("label", "")),
            before_word_id=int(d.get("before_word_id", -1)),
            duration=float(d.get("duration") or 0.0),
            start_at=_as_time(d.get("start_at")) or 0.0,
            end_at=_as_time(d.get("end_at")),
            gain_db=float(d.get("gain_db") or 0.0),
            enabled=bool(d.get("enabled", True)),
        )


@dataclass
class EDL:
    cuts: list[Cut]
    #: Audio added to the episode, in the order it was added. An EDL written
    #: before inserts existed simply has none, which is why this defaults.
    inserts: list[Insert] = field(default_factory=list)

    @property
    def enabled(self) -> list[Cut]:
        return [c for c in self.cuts if c.enabled]

    def add(self, cut: Cut) -> None:
        self.cuts.append(cut)

    def set_enabled(self, cut_id: str, enabled: bool) -> bool:
        """Switch a cut on or off. Either answer settles a proposal."""
        for i, c in enumerate(self.cuts):
            if c.id == cut_id:
                self.cuts[i] = replace(c, enabled=enabled, proposed=False)
                return True
        return False

    def to_dict(self) -> dict:
        return {
            "cuts": [c.to_dict() for c in self.cuts],
            "inserts": [i.to_dict() for i in self.inserts],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "EDL":
        return cls(
            cuts=[Cut.from_dict(c) for c in d.get("cuts", [])],
            inserts=[Insert.from_dict(i) for i in d.get("inserts", [])],
        )

    def save(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
        )

    @classmethod
    def load(cls, path: str | Path) -> "EDL":
        p = Path(path)
        if not p.exists():
            return cls(cuts=[])
        return cls.from_dict(json.loads(p.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# Normalising a set of cuts
# ---------------------------------------------------------------------------


def sort_cuts(cuts: Iterable[Cut], transcript: Transcript) -> list[Cut]:
    """Reading order. Unknown word ids sort last rather than raising."""

    def key(c: Cut) -> tuple[int, int]:
        try:
            return (transcript.position(c.start_word_id), transcript.position(c.end_word_id))
        except KeyError:
            return (10**9, 10**9)

    return sorted(cuts, key=key)


def merge_overlapping(cuts: Iterable[Cut], transcript: Transcript) -> list[Cut]:
    """Fuse cuts that overlap or sit directly next to each other.

    Needed because chunked LLM calls overlap, so the same filler word can be
    proposed twice, and because two adjacent single-word cuts should become one
    join rather than two.

    The merged cut keeps the earliest start and latest end. Its reason is the
    first contributor's; notes are joined. "user" wins over "ai" as the source,
    so a merged cut is never presented as purely the AI's idea.

    Cuts that are still suggestions never fuse with cuts that are not: a
    suggested passage sits over the filler cuts inside it, and answering it is
    what collapses the two (see EditHistory.set_enabled).
    """
    ordered = [c for c in sort_cuts(cuts, transcript) if transcript.has_word(c.start_word_id)]
    out: list[Cut] = []
    for cut in ordered:
        if not out:
            out.append(cut)
            continue
        prev = out[-1]
        prev_end = transcript.position(prev.end_word_id)
        cur_start = transcript.position(cut.start_word_id)
        # A suggestion and a decided cut are different kinds of thing, so they
        # never fuse. Fusing them was wrong in both directions: an unanswered
        # passage swallowing the filler cuts inside it came out enabled and
        # cut itself, and the other way round an answered cut would have gone
        # back to being a question. On the real episode every passage the
        # model proposed contained filler cuts, so this was not an edge case:
        # it applied both of them unasked, which is the one thing the pass
        # exists not to do.
        if prev.proposed != cut.proposed:
            out.append(cut)
            continue
        if cur_start <= prev_end + 1:
            cur_end = transcript.position(cut.end_word_id)
            end_word_id = (
                cut.end_word_id if cur_end > prev_end else prev.end_word_id
            )
            notes = [n for n in (prev.note, cut.note) if n]
            out[-1] = replace(
                prev,
                end_word_id=end_word_id,
                source="user" if "user" in (prev.source, cut.source) else prev.source,
                note="; ".join(dict.fromkeys(notes)),
                # Both halves agree about being a suggestion by now, so only
                # `enabled` has to be decided: the enabled one wins, and
                # merging can never silently stop removing something somebody
                # asked to remove.
                enabled=prev.enabled or cut.enabled,
                # Each hand-placed edge belongs to the end it was placed at, so
                # the merged cut keeps the start he set and the end he set,
                # dropping whichever one is now in the middle.
                start_at=prev.start_at,
                end_at=(cut.end_at if cur_end > prev_end else prev.end_at),
            )
        else:
            out.append(cut)
    return out


def validate_cuts(
    proposed: Iterable[dict],
    transcript: Transcript,
    max_cut_seconds: float,
    source: Source = "ai",
    mode: str = "tidy",
) -> tuple[list[Cut], list[Rejection]]:
    """Turn raw proposed cuts into Cut objects, refusing anything unsafe.

    A cut is rejected when it:
      * is not an object with integer word ids,
      * names a word id the transcript does not have,
      * runs backwards (end before start),
      * carries a reason outside the allowed set,
      * overlaps a cut already accepted,
      * is longer than ``max_cut_seconds`` -- unless its reason is
        "instruction", i.e. the user asked for that part to go.

    In ``mode="regions"`` two further things happen: the reason must be a
    passage-level one, and the range is widened to whole sentences before any
    other check, then refused if it is still shorter than
    ``MIN_REGION_WORDS``. Widening is what puts the splice in the pause at a
    sentence boundary -- 220ms on the real episode, against 0ms between two
    ordinary words -- which is the entire point of the pass. A region also
    comes back ``proposed`` and not ``enabled``: suggested, not cut.

    Returns (accepted, rejections). Rejections are never silently dropped;
    the caller logs them.
    """
    accepted: list[Cut] = []
    rejections: list[Rejection] = []
    # Positions already claimed by an accepted cut.
    claimed: list[tuple[int, int]] = []

    for raw in proposed:
        if not isinstance(raw, dict):
            rejections.append(Rejection("not_an_object", f"expected object, got {type(raw).__name__}", {"raw": repr(raw)}))
            continue

        try:
            start_id = _as_int(raw["start_word_id"])
            end_id = _as_int(raw["end_word_id"])
        except (KeyError, TypeError, ValueError) as exc:
            rejections.append(Rejection("bad_ids", str(exc) or "missing or non-integer word id", raw))
            continue

        reason = raw.get("reason", "other")
        note = raw.get("note", "")
        if not isinstance(note, str):
            note = str(note)
        if reason not in REASONS:
            rejections.append(Rejection("bad_reason", f"reason {reason!r} not in {REASONS}", raw))
            continue

        if not transcript.has_word(start_id):
            rejections.append(Rejection("unknown_word_id", f"start_word_id {start_id} not in transcript", raw))
            continue
        if not transcript.has_word(end_id):
            rejections.append(Rejection("unknown_word_id", f"end_word_id {end_id} not in transcript", raw))
            continue

        a = transcript.position(start_id)
        b = transcript.position(end_id)
        if b < a:
            rejections.append(Rejection("reversed", f"end_word_id {end_id} comes before start_word_id {start_id}", raw))
            continue

        if mode == "regions":
            if reason not in REGION_REASONS and reason != "instruction":
                rejections.append(
                    Rejection("bad_reason", f"reason {reason!r} is not a passage reason", raw)
                )
                continue
            a, b = widen_to_boundaries(transcript.words, a, b)
            if b - a + 1 < MIN_REGION_WORDS:
                rejections.append(
                    Rejection(
                        "too_small",
                        f"{b - a + 1} words is not a passage (minimum {MIN_REGION_WORDS})",
                        raw,
                    )
                )
                continue
            start_id = transcript.words[a].id
            end_id = transcript.words[b].id

        span = transcript.span_seconds(start_id, end_id)
        if span > max_cut_seconds and reason != "instruction":
            rejections.append(
                Rejection(
                    "too_long",
                    f"{span:.1f}s exceeds max {max_cut_seconds:.0f}s and reason is {reason!r}, not 'instruction'",
                    raw,
                )
            )
            continue

        overlap = next(((x, y) for x, y in claimed if a <= y and b >= x), None)
        if overlap is not None:
            rejections.append(
                Rejection(
                    "overlaps",
                    f"words {a}-{b} overlap an accepted cut at words {overlap[0]}-{overlap[1]}",
                    raw,
                )
            )
            continue

        claimed.append((a, b))
        # The passage pass suggests and the word pass acts. Dropping whole
        # passages out of an episode unasked is too big a thing to do on the
        # model's word alone, so a region arrives marked and costs nothing
        # until he accepts it. A tidy cut is one button he already pressed,
        # and one button puts the whole group back, so it applies itself.
        proposing = mode == "regions" and source == "ai"
        accepted.append(
            Cut.new(
                start_id, end_id, source, reason, note,
                enabled=not proposing, proposed=proposing,
            )
        )

    return accepted, rejections


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        raise TypeError("word id must be an integer, not a bool")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != int(value):
            raise ValueError(f"word id {value} is not a whole number")
        return int(value)
    if isinstance(value, str):
        return int(value.strip())
    raise TypeError(f"word id must be an integer, got {type(value).__name__}")
