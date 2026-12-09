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


def whole_sentences(
    words: Sequence["Word"], first: int, last: int
) -> tuple[int, int]:
    """Widen the positions [first, last] out to cover whole sentences.

    A region cut removes complete sentences or nothing. Widening rather than
    narrowing is deliberate: it can never leave a half sentence behind, which
    is the one outcome that makes the export ungrammatical. The caller still
    checks the result against its own length limit.
    """
    if not words:
        return first, last
    bounds = sorted(sentence_starts(words) | {len(words)})
    start = max((b for b in bounds if b <= first), default=0)
    end = min((b for b in bounds if b > last), default=len(words))
    return start, end - 1
