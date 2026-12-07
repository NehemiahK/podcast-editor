"""The whisper.cpp backend's own arithmetic, without the model.

whisper.cpp hands back one piece per word and no sentence structure at all,
so the paragraph grouping faster-whisper gives for free has to be rebuilt
here. That grouping is what the window renders and what the AI pass reads,
so it is worth pinning down. None of this needs the 1.5 GB of weights.
"""

from __future__ import annotations

from podcut.config import Settings, WhisperConfig
from podcut.transcribe import _group_into_segments
from podcut.transcript import Word


def words(spec: list[tuple[str, float, float]]) -> list[Word]:
    return [
        Word(id=i + 1, text=text, start=start, end=end)
        for i, (text, start, end) in enumerate(spec)
    ]


def run(spec) -> list[list[str]]:
    ws = words(spec)
    by_id = {w.id: w for w in ws}
    return [[by_id[i].text for i in s.word_ids] for s in _group_into_segments(ws)]


def steady(texts: list[str], word_s: float = 0.3) -> list[tuple[str, float, float]]:
    """Words with no pause between them, so only punctuation can split them."""
    return [(t, i * word_s, i * word_s + word_s) for i, t in enumerate(texts)]


def test_a_sentence_ends_a_paragraph():
    assert run(steady(["one", "two.", "three", "four"])) == [
        ["one", "two."], ["three", "four"]
    ]


def test_question_and_exclamation_marks_end_one_too():
    assert run(steady(["really?", "yes!", "ok"])) == [["really?"], ["yes!"], ["ok"]]


def test_a_full_stop_inside_quotes_still_ends_it():
    """`he said "stop."` ends the sentence; the quote is not a new word."""
    assert run(steady(['he', 'said', '"stop."', 'then'])) == [
        ["he", "said", '"stop."'], ["then"]
    ]


def test_an_abbreviation_is_not_a_sentence_end_we_can_detect():
    """Known limit, written down rather than pretended away: "Mr." splits.

    It costs a paragraph break in the middle of a sentence, which is ugly and
    harmless -- no cut depends on where a segment starts.
    """
    assert run(steady(["Mr.", "Cohen", "spoke"])) == [["Mr."], ["Cohen", "spoke"]]


def test_a_long_pause_ends_a_paragraph_without_punctuation():
    assert run([("one", 0.0, 0.3), ("two", 0.3, 0.6), ("three", 2.0, 2.3)]) == [
        ["one", "two"], ["three"]
    ]


def test_a_short_pause_does_not():
    assert run([("one", 0.0, 0.3), ("two", 0.9, 1.2)]) == [["one", "two"]]


def test_a_paragraph_cannot_run_on_forever():
    """Unpunctuated speech is common; a 400-word block would be unreadable."""
    out = run(steady([f"w{i}" for i in range(50)]))
    assert all(len(p) <= 22 for p in out)
    assert sum(len(p) for p in out) == 50


def test_every_word_lands_in_exactly_one_paragraph():
    spec = steady(["a", "b.", "c", "d", "e."]) 
    out = run(spec)
    assert [w for p in out for w in p] == [t for t, _, _ in spec]


def test_paragraphs_are_timed_from_their_own_words():
    ws = words([("one", 0.0, 0.5), ("two.", 0.5, 1.0), ("three", 3.0, 3.5)])
    segs = _group_into_segments(ws)
    assert (segs[0].start, segs[0].end) == (0.0, 1.0)
    assert (segs[1].start, segs[1].end) == (3.0, 3.5)
    assert [s.id for s in segs] == [0, 1]


def test_no_words_makes_no_paragraphs():
    assert _group_into_segments([]) == []


# --------------------------------------------------------------- the default

def test_the_default_backend_is_the_one_with_usable_timings():
    """Recorded so a stray edit -- or a speed comparison -- cannot undo it.

    whisper.cpp is the faster backend and was the default for that reason, but
    it tiles its word timestamps: each word runs to the start of the next, so
    the pauses are swallowed and the boundaries drift. Cutting a single "um"
    then removes the wrong audio. faster-whisper is 2.2x slower and correct.
    README section 8 has the numbers.
    """
    cfg = Settings.from_env(env={}).whisper
    assert cfg.backend == "faster-whisper"
    assert cfg.model == "large-v3-turbo"


def test_both_backends_get_turbo():
    """medium is cheaper on the CPU and still not worth it.

    It tidies the speech up, writing down about half the stutters this app
    exists to cut, so the slower weights come with the CPU backend too.
    """
    for name in ("faster-whisper", "whisper.cpp", "whispercpp"):
        cfg = Settings.from_env(env={"PODCUT_ASR_BACKEND": name}).whisper
        assert cfg.backend == name
        assert cfg.model == "large-v3-turbo", name


def test_naming_the_weights_still_wins():
    """DEFAULT_MODELS is a default, not an override."""
    cfg = Settings.from_env(
        env={"PODCUT_ASR_BACKEND": "faster-whisper", "PODCUT_WHISPER_MODEL": "large-v3"}
    ).whisper
    assert cfg.model == "large-v3"


def test_an_unknown_backend_keeps_the_default_weights():
    """A typo in the env var should not also silently change the model."""
    cfg = Settings.from_env(env={"PODCUT_ASR_BACKEND": "wisper.cpp"}).whisper
    assert cfg.model == WhisperConfig().model
