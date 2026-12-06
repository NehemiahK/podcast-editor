"""Edit Decision List: the single source of truth for what gets removed.

A cut is a closed range of word ids, inclusive on both ends. Nothing here
touches audio or time; converting an EDL into audio cut points is
podcut/cutpoints.py's job.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable, Literal

from .transcript import Transcript

Source = Literal["ai", "user"]
Reason = Literal["filler", "retake", "instruction", "other"]
REASONS: tuple[str, ...] = ("filler", "retake", "instruction", "other")


@dataclass(frozen=True)
class Cut:
    id: str
    start_word_id: int
    end_word_id: int
    source: Source
    reason: str
    note: str = ""
    enabled: bool = True

    @staticmethod
    def new(
        start_word_id: int,
        end_word_id: int,
        source: Source,
        reason: str,
        note: str = "",
        enabled: bool = True,
    ) -> "Cut":
        return Cut(
            id=uuid.uuid4().hex[:12],
            start_word_id=start_word_id,
            end_word_id=end_word_id,
            source=source,
            reason=reason,
            note=note,
            enabled=enabled,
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
        )


@dataclass(frozen=True)
class Rejection:
    """A proposed cut that was refused, kept so it can be logged and reviewed."""

    code: str
    detail: str
    cut: dict

    def to_dict(self) -> dict:
        return {"code": self.code, "detail": self.detail, "cut": self.cut}


@dataclass
class EDL:
    cuts: list[Cut]

    @property
    def enabled(self) -> list[Cut]:
        return [c for c in self.cuts if c.enabled]

    def add(self, cut: Cut) -> None:
        self.cuts.append(cut)

    def set_enabled(self, cut_id: str, enabled: bool) -> bool:
        for i, c in enumerate(self.cuts):
            if c.id == cut_id:
                self.cuts[i] = replace(c, enabled=enabled)
                return True
        return False

    def to_dict(self) -> dict:
        return {"cuts": [c.to_dict() for c in self.cuts]}

    @classmethod
    def from_dict(cls, d: dict) -> "EDL":
        return cls(cuts=[Cut.from_dict(c) for c in d.get("cuts", [])])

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
            )
        else:
            out.append(cut)
    return out


def validate_cuts(
    proposed: Iterable[dict],
    transcript: Transcript,
    max_cut_seconds: float,
    source: Source = "ai",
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
        accepted.append(Cut.new(start_id, end_id, source, reason, note))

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
