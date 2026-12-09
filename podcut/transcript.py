"""Transcript data model.

A transcript is IMMUTABLE after transcription. Nothing in the editing pipeline
writes to it; all edits live in the EDL (see podcut/edl.py). That split is what
makes "the original is never modified" true by construction rather than by
discipline.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence


@dataclass(frozen=True)
class Word:
    id: int
    text: str
    start: float
    end: float
    speaker: str | None = None
    confidence: float = 1.0

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Segment:
    """A display grouping of words: roughly a sentence or a paragraph."""

    id: int
    word_ids: tuple[int, ...]
    start: float
    end: float
    speaker: str | None = None


@dataclass(frozen=True)
class Transcript:
    audio_path: str
    duration: float
    sample_rate: int
    channels: int
    language: str
    model: str
    words: tuple[Word, ...]
    segments: tuple[Segment, ...]
    _index: dict[int, int] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Map word id -> position in self.words. Ids are assigned sequentially at
        # transcription time, but never rely on that: always go through the map.
        object.__setattr__(self, "_index", {w.id: i for i, w in enumerate(self.words)})

    # -- lookups ---------------------------------------------------------

    def has_word(self, word_id: int) -> bool:
        return word_id in self._index

    def position(self, word_id: int) -> int:
        """Position of a word id in reading order. Raises KeyError if unknown."""
        return self._index[word_id]

    def word(self, word_id: int) -> Word:
        return self.words[self._index[word_id]]

    def word_at_position(self, pos: int) -> Word:
        return self.words[pos]

    def words_between(self, start_word_id: int, end_word_id: int) -> tuple[Word, ...]:
        a = self.position(start_word_id)
        b = self.position(end_word_id)
        return self.words[a : b + 1]

    def span_seconds(self, start_word_id: int, end_word_id: int) -> float:
        words = self.words_between(start_word_id, end_word_id)
        return words[-1].end - words[0].start

    def text_between(self, start_word_id: int, end_word_id: int) -> str:
        return " ".join(w.text for w in self.words_between(start_word_id, end_word_id))

    @property
    def n_words(self) -> int:
        return len(self.words)

    # -- LLM input formatting -------------------------------------------

    def format_lines(
        self,
        first_word_id: int | None = None,
        last_word_id: int | None = None,
    ) -> str:
        """Render as numbered words grouped into lines, one line per segment.

            [1023] so [1024] um [1025] what [1026] I [1027] wanted

        This is the exact shape the LLM sees. Word ids are the contract: the
        model may only answer with ids it was shown.
        """
        lo = self.position(first_word_id) if first_word_id is not None else 0
        hi = self.position(last_word_id) if last_word_id is not None else len(self.words) - 1
        allowed = {w.id for w in self.words[lo : hi + 1]}

        lines: list[str] = []
        for seg in self.segments:
            ids = [wid for wid in seg.word_ids if wid in allowed]
            if not ids:
                continue
            body = " ".join(f"[{wid}] {self.word(wid).text}" for wid in ids)
            prefix = f"{seg.speaker}: " if seg.speaker else ""
            lines.append(prefix + body)
        return "\n".join(lines)

    # -- serialisation ---------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "audio_path": self.audio_path,
            "duration": self.duration,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "language": self.language,
            "model": self.model,
            "words": [
                {
                    "id": w.id,
                    "text": w.text,
                    "start": round(w.start, 4),
                    "end": round(w.end, 4),
                    "speaker": w.speaker,
                    "confidence": round(w.confidence, 4),
                }
                for w in self.words
            ],
            "segments": [
                {
                    "id": s.id,
                    "word_ids": list(s.word_ids),
                    "start": round(s.start, 4),
                    "end": round(s.end, 4),
                    "speaker": s.speaker,
                }
                for s in self.segments
            ],
        }

    @classmethod
    def from_dict(cls, d: dict) -> Transcript:
        return cls(
            audio_path=d["audio_path"],
            duration=float(d["duration"]),
            sample_rate=int(d["sample_rate"]),
            channels=int(d["channels"]),
            language=d["language"],
            model=d["model"],
            words=tuple(
                Word(
                    id=int(w["id"]),
                    text=w["text"],
                    start=float(w["start"]),
                    end=float(w["end"]),
                    speaker=w.get("speaker"),
                    confidence=float(w.get("confidence", 1.0)),
                )
                for w in d["words"]
            ),
            segments=tuple(
                Segment(
                    id=int(s["id"]),
                    word_ids=tuple(int(i) for i in s["word_ids"]),
                    start=float(s["start"]),
                    end=float(s["end"]),
                    speaker=s.get("speaker"),
                )
                for s in d["segments"]
            ),
        )

    def save(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
        )

    @classmethod
    def load(cls, path: str | Path) -> Transcript:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


# -- sentences -------------------------------------------------------------
#
# Where a sentence begins is the one structural boundary this app trusts, and
# two separate things need it: speaker labels settle a sentence at a time
# (podcut/diarize.py), and a region cut removes whole sentences so that the
# splice lands in the pause at the end of one (podcut/edl.py). Measured on the
# 70-minute episode, a sentence boundary has a median gap of 220ms and 82% of
# them exceed 50ms, against 0ms and 5% for an ordinary word boundary -- which
# is the whole reason cutting on them sounds clean and cutting between words
# does not.

SENTENCE_END = re.compile(r"[.?!\u2026][\"')\]]*$")


def sentence_starts(words: Sequence["Word"]) -> set[int]:
    """Positions where a new sentence begins, by the transcript's punctuation.

    Whisper punctuates conversational speech unevenly -- the median sentence
    on the real episode is 12 words and the longest runs to 425 -- so this is
    a guide, not a grammar.
    """
    return {0} | {
        i
        for i in range(1, len(words))
        if SENTENCE_END.search(words[i - 1].text.strip())
    }


MIN_PAUSE_S = 0.2
"""A gap this long counts as a boundary, the same as a full stop does."""

WIDEN_BUDGET = 50
"""How far a region may be stretched, in words, to reach a clean join.

Punctuation alone was not enough, and the real episode is why. The median
sentence there is 12 words, but 46% of the episode sits inside a "sentence"
of more than 100 words, because whisper stops punctuating long conversational
stretches. Widening to punctuation turned a forty-word digression into a
309-word cut that took the good material either side of it with it.

Measured over 400 synthetic proposals of 30-60 words across the episode,
against widening to punctuation alone:

    words added      median    90th    worst
    punctuation           0     110      403
    this                  0      33       49

    joins landing in 50ms+ of silence:  77% either way

So the cap costs nothing in join quality and bounds the damage at about
twenty seconds. Fifty was chosen for that: at 30 the joins fall to 68%.
"""


def pauses(words: Sequence["Word"], least: float = MIN_PAUSE_S) -> set[int]:
    """Indices preceded by an audible gap.

    Most word-to-word gaps are exactly zero -- whisper hands out contiguous
    times within a phrase -- so this finds 658 boundaries in 11,001 words
    against 348 full stops, and more than half of those are places the
    punctuation never marked.
    """
    return {
        i
        for i in range(1, len(words))
        if words[i].start - words[i - 1].end > least
    }


def widen_to_boundaries(
    words: Sequence["Word"], first: int, last: int, budget: int = WIDEN_BUDGET
) -> tuple[int, int]:
    """Widen [first, last] out to the quietest place within reach.

    A splice sounds clean when it lands in silence. Punctuation used to stand
    in for that, on the grounds that a full stop has a median 220ms gap after
    it against 0ms for an ordinary word boundary -- but it is only a proxy,
    and on this transcript the proxy fails for nearly half the episode, where
    whisper simply stops punctuating. So this looks at the silence itself and
    takes the biggest gap it can reach, which is a full stop where there is
    one and a breath where there is not.

    Widening never runs past `budget` words, because a cut that swallows a
    minute of good material to find a better join is the worse answer. See
    WIDEN_BUDGET: the cap turns out to cost nothing in join quality.
    """
    if not words:
        return first, last

    def gap(i: int) -> float:
        if i <= 0 or i >= len(words):
            # The ends of the episode need no splice at all, so they are a
            # clean join -- but only as good as a pause, never better. Making
            # them unbeatable pulled every cut near the start of an episode
            # out to the first word, which is the over-reaching this is here
            # to stop.
            return MIN_PAUSE_S
        return words[i].start - words[i - 1].end

    # Leftwards from `first`, rightwards from `last + 1`; both name the
    # position that starts the kept text, so the range is [start, end - 1].
    def reach(origin: int, step: int) -> int:
        limit = max(0, min(len(words), origin + step * budget))
        in_reach = [i for i in range(origin, limit + step, step)
                    if 0 <= i <= len(words)]
        if not in_reach:
            return origin
        # Quietest wins; a tie goes to the one that cuts least.
        return max(in_reach, key=lambda i: (round(gap(i), 3), -abs(i - origin)))

    return reach(first, -1), reach(last + 1, 1) - 1
