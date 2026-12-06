"""Shared transcript builders."""

from __future__ import annotations

import pytest

from podcut.transcript import Segment, Transcript, Word


def build_transcript(
    spec: list[tuple[str, float, float]],
    duration: float | None = None,
    words_per_segment: int = 6,
) -> Transcript:
    """Build a transcript from (text, start, end) triples. Ids start at 1."""
    words = tuple(
        Word(id=i + 1, text=text, start=start, end=end)
        for i, (text, start, end) in enumerate(spec)
    )
    segments = []
    for seg_index, pos in enumerate(range(0, len(words), words_per_segment)):
        group = words[pos : pos + words_per_segment]
        segments.append(
            Segment(
                id=seg_index,
                word_ids=tuple(w.id for w in group),
                start=group[0].start,
                end=group[-1].end,
            )
        )
    return Transcript(
        audio_path="fake.wav",
        duration=duration if duration is not None else (words[-1].end + 1.0 if words else 1.0),
        sample_rate=44100,
        channels=1,
        language="en",
        model="test",
        words=words,
        segments=tuple(segments),
    )


def evenly_spaced(n: int, word_s: float = 0.4, gap_s: float = 0.1, start: float = 1.0):
    """n words of word_s each, separated by gap_s."""
    spec = []
    t = start
    for i in range(n):
        spec.append((f"w{i + 1}", t, t + word_s))
        t += word_s + gap_s
    return spec


@pytest.fixture
def t10() -> Transcript:
    """10 words: 0.4s each, 0.1s gaps, first word starts at 1.0s.

    word 1: 1.0 - 1.4      word 6:  3.5 - 3.9
    word 2: 1.5 - 1.9      word 7:  4.0 - 4.4
    word 3: 2.0 - 2.4      word 8:  4.5 - 4.9
    word 4: 2.5 - 2.9      word 9:  5.0 - 5.4
    word 5: 3.0 - 3.4      word 10: 5.5 - 5.9
    """
    return build_transcript(evenly_spaced(10), duration=7.0)
