"""Speaker labelling: the arithmetic, without a model or an audio file.

`diarize.diarize` needs 36 MB of ONNX and the audio. `diarize.label` needs
neither -- it is turns plus word timestamps -- and it is where the decisions
that can go wrong live: overlapping turns, words that straddle a handover,
words no turn covers, and which name a segment gets when its sentence spans
two voices.
"""

from __future__ import annotations

import pytest

from podcut.diarize import (
    Turn, available, label, models_present, speaker_at, speaker_names, summary,
)

from .conftest import build_transcript


def turns(*spec: tuple[float, float, int]) -> list[Turn]:
    return [Turn(start=a, end=b, speaker=s) for a, b, s in spec]


# -- who owns a word -------------------------------------------------------


def test_the_speaker_of_a_word_inside_one_turn():
    assert speaker_at(turns((0.0, 10.0, 3)), 2.0, 2.5) == 3


def test_a_word_with_no_turn_has_no_speaker():
    assert speaker_at(turns((0.0, 1.0, 0)), 5.0, 5.5) is None
    assert speaker_at([], 1.0, 2.0) is None


def test_a_word_straddling_a_handover_goes_to_the_larger_share():
    two = turns((0.0, 5.0, 0), (5.0, 10.0, 1))
    assert speaker_at(two, 4.6, 5.2) == 0   # 0.4s against 0.2s
    assert speaker_at(two, 4.9, 5.6) == 1   # 0.1s against 0.6s


def test_overlapping_turns_go_to_whoever_covers_more_of_the_word():
    """People talk over each other; pyannote reports both."""
    both = turns((0.0, 6.0, 0), (5.0, 12.0, 1))
    assert speaker_at(both, 5.1, 5.4) == 0   # inside both, nearer 0's middle
    assert speaker_at(both, 5.8, 7.0) == 1   # 0.2s of 0 against 1.2s of 1


def test_touching_a_turn_at_a_single_point_is_not_overlap():
    assert speaker_at(turns((0.0, 5.0, 0)), 5.0, 6.0) is None


# -- naming ----------------------------------------------------------------


def test_speakers_are_numbered_by_how_much_they_talk():
    """Speaker 1 should be the host, not whoever happened to go first."""
    guest_first = turns((0.0, 5.0, 7), (5.0, 60.0, 2), (60.0, 65.0, 7))
    assert speaker_names(guest_first) == {2: "Speaker 1", 7: "Speaker 2"}


def test_naming_is_stable_when_two_speak_for_the_same_time():
    even = turns((0.0, 10.0, 5), (10.0, 20.0, 1))
    assert speaker_names(even) == {1: "Speaker 1", 5: "Speaker 2"}


def test_names_can_be_overridden_by_position():
    given = turns((0.0, 50.0, 4), (50.0, 60.0, 9))
    names = speaker_names(given, {"1": "Dad", "2": "Guest"})
    assert names == {4: "Dad", 9: "Guest"}


def test_an_override_for_a_speaker_who_is_not_there_is_ignored():
    names = speaker_names(turns((0.0, 5.0, 0)), {"1": "Dad", "2": "Nobody"})
    assert names == {0: "Dad"}


# -- labelling a transcript ------------------------------------------------


@pytest.fixture
def two_voices():
    """Six words: three each side of a handover at 3.0s."""
    return build_transcript(
        [("hello", 0.5, 0.9), ("there", 1.0, 1.4), ("friend", 1.5, 1.9),
         ("good", 3.2, 3.6), ("to", 3.7, 3.9), ("be", 4.0, 4.4)],
        duration=5.0, words_per_segment=3,
    )


def test_labelling_fills_in_words_and_segments(two_voices):
    out = label(two_voices, turns((0.0, 3.0, 0), (3.0, 5.0, 1)))
    assert [w.speaker for w in out.words] == ["Speaker 1"] * 3 + ["Speaker 2"] * 3
    assert [s.speaker for s in out.segments] == ["Speaker 1", "Speaker 2"]


def test_a_segment_spanning_a_handover_goes_to_the_majority():
    """One sentence, one label: whoever says most of it.

    Whisper's segments are sentence-ish and sometimes straddle a handover, so
    there is no honest answer here -- the majority is what a reader would say.
    """
    tx = build_transcript(
        [("and", 0.2, 0.6), ("yes", 2.2, 2.6), ("it", 2.7, 3.1), ("was", 3.2, 3.6)],
        duration=20.0, words_per_segment=4,
    )
    # Speaker 1 is the long-winded one, but says only the first word of this
    # particular sentence.
    out = label(tx, turns((0.0, 2.0, 0), (2.0, 4.0, 1), (4.0, 20.0, 0)))
    assert [w.speaker for w in out.words] == ["Speaker 1", "Speaker 2",
                                              "Speaker 2", "Speaker 2"]
    assert out.segments[0].speaker == "Speaker 2"


def test_a_word_no_turn_covers_keeps_the_previous_speaker(two_voices):
    """One stray word must not split a sentence in two."""
    out = label(two_voices, turns((0.0, 1.45, 0), (1.95, 5.0, 0)))
    assert [w.speaker for w in out.words] == ["Speaker 1"] * 6


def test_labelling_with_no_turns_changes_nothing(two_voices):
    out = label(two_voices, [])
    assert out is two_voices
    assert all(w.speaker is None for w in out.words)


def test_labelling_does_not_touch_the_timings(two_voices):
    out = label(two_voices, turns((0.0, 3.0, 0), (3.0, 5.0, 1)))
    assert [(w.id, w.start, w.end, w.text) for w in out.words] == \
           [(w.id, w.start, w.end, w.text) for w in two_voices.words]
    assert out.duration == two_voices.duration


def test_labels_survive_a_save_and_load(two_voices, tmp_path):
    from podcut.transcript import Transcript

    out = label(two_voices, turns((0.0, 3.0, 0), (3.0, 5.0, 1)))
    path = tmp_path / "transcript.json"
    out.save(path)
    assert Transcript.load(path).words[-1].speaker == "Speaker 2"


def test_the_llm_sees_the_speaker_on_every_line(two_voices):
    out = label(two_voices, turns((0.0, 3.0, 0), (3.0, 5.0, 1)))
    lines = out.format_lines().splitlines()
    assert lines[0].startswith("Speaker 1: [1] hello")
    assert lines[1].startswith("Speaker 2: [4] good")


def test_summary_reports_each_voice_longest_first(two_voices):
    out = label(two_voices, turns((0.0, 1.45, 0), (1.45, 5.0, 1)))
    rows = summary(out)
    assert [who for who, _, _ in rows] == ["Speaker 1", "Speaker 2"]
    assert sum(n for _, _, n in rows) == 6


def test_summary_of_an_unlabelled_transcript_is_empty(two_voices):
    assert summary(two_voices) == []


# -- degrading -------------------------------------------------------------


def test_models_are_looked_for_where_the_environment_says(tmp_path, monkeypatch):
    monkeypatch.setenv("PODCUT_DIARIZE_MODELS", str(tmp_path))
    assert models_present() is False

    (tmp_path / "segmentation.onnx").write_bytes(b"x")
    assert models_present() is False          # still missing the embedding model
    (tmp_path / "embedding.onnx").write_bytes(b"x")
    assert models_present() is True
    assert available() is True                # sherpa-onnx is installed here


def test_an_empty_model_file_does_not_count(tmp_path, monkeypatch):
    """A download that failed half way leaves a zero-byte file behind."""
    monkeypatch.setenv("PODCUT_DIARIZE_MODELS", str(tmp_path))
    (tmp_path / "segmentation.onnx").write_bytes(b"")
    (tmp_path / "embedding.onnx").write_bytes(b"")
    assert models_present() is False


def test_diarize_without_models_says_so_rather_than_failing(tmp_path, monkeypatch):
    from podcut.config import DiarizeConfig
    from podcut.diarize import DiarizationUnavailable, diarize

    monkeypatch.setenv("PODCUT_DIARIZE_MODELS", str(tmp_path))
    with pytest.raises(DiarizationUnavailable, match="speaker models are not in"):
        diarize("whatever.wav", DiarizeConfig())


# -- sentences that hold two voices ----------------------------------------
#
# Whisper's segments are sentence-ish and pay no attention to who is talking,
# so one of them can hold a question and its answer. Labelling that by
# majority vote puts one name on two voices. Splitting every sentence where
# the labels differ is worse: most differences are a few words at an
# approximate boundary. These tests pin down where the line is.


def long_talk(words_per_segment: int = 12) -> "object":
    """One 24-word sentence, a word every second, handed over in the middle.

    Twelve words each side. A voice has to hold the floor for `MIN_RUN_WORDS`
    to be believed inside one unpunctuated stretch, and on the real episode
    six would not be: 39 of the 43 runs that short are artifacts.
    """
    return build_transcript(
        [(f"w{i}", float(i), float(i) + 0.9) for i in range(24)],
        duration=30.0, words_per_segment=words_per_segment,
    )


def test_a_sentence_holding_a_real_handover_is_split_in_two():
    tx = long_talk()
    out = label(tx, turns((0.0, 12.0, 0), (12.0, 30.0, 1)))
    assert [s.speaker for s in out.segments] == ["Speaker 2", "Speaker 1"]
    # Every word is still there, once, in order, with its own id.
    assert [i for s in out.segments for i in s.word_ids] == [w.id for w in tx.words]


def test_the_parts_of_a_split_sentence_are_timed_from_their_own_words():
    out = label(long_talk(), turns((0.0, 12.0, 0), (12.0, 30.0, 1)))
    first, second = out.segments
    assert (first.start, first.end) == (0.0, 11.9)
    assert (second.start, second.end) == (12.0, 23.9)
    assert first.end < second.start


def test_a_few_stray_words_do_not_split_a_sentence():
    """Three words of the other voice is the boundary being approximate."""
    tx = long_talk(words_per_segment=24)
    out = label(tx, turns((0.0, 9.0, 0), (9.0, 12.0, 1), (12.0, 20.0, 0)))
    assert len(out.segments) == 1
    assert out.segments[0].speaker == "Speaker 1"


def test_a_sentence_split_evenly_keeps_the_voice_that_began_it():
    tx = build_transcript(
        [("a", 0.0, 0.4), ("b", 0.5, 0.9), ("c", 2.2, 2.6), ("d", 2.7, 3.1)],
        duration=4.0, words_per_segment=4,
    )
    first = label(tx, turns((0.0, 2.0, 0), (2.0, 4.0, 1)))
    again = label(tx, turns((2.0, 4.0, 1), (0.0, 2.0, 0)))
    assert first.segments[0].speaker == again.segments[0].speaker == "Speaker 1"
    assert len(first.segments) == 1


def handover_at(out) -> int:
    """The position where the voice changes, counted in words."""
    return next(
        i for i in range(1, len(out.words))
        if out.words[i].speaker != out.words[i - 1].speaker
    )


def sentences(*lengths: int, word_s: float = 0.45, step: float = 0.5):
    """Words with a full stop ending each run of `lengths`, contiguous in time.

    No audible gaps anywhere, so punctuation is the only boundary available --
    which is the case these tests are about.
    """
    spec, n = [], 0
    for length in lengths:
        for position in range(length):
            text = f"w{n}" + ("." if position == length - 1 else "")
            spec.append((text, n * step, n * step + word_s))
            n += 1
    return build_transcript(spec, duration=n * step + 2.0, words_per_segment=6)


def test_a_handover_inside_a_sentence_settles_onto_the_sentence_start():
    """A change of voice two words into a sentence is the boundary being
    approximate, not someone interrupting. The sentence goes to one voice."""
    tx = sentences(6, 6)
    # The model puts the handover two words into the second sentence.
    out = label(tx, turns((0.0, 4.0, 0), (4.0, 10.0, 1)))
    assert handover_at(out) == 6, "it belongs at the sentence, not two words in"
    assert len(out.segments) == 2
    assert out.segments[1].word_ids == tuple(w.id for w in tx.words[6:])


def test_a_long_sentence_is_not_handed_over_wholesale():
    """The guard is how long each voice holds the floor, not how far the
    boundary is from a full stop. Whisper sometimes stops punctuating for
    hundreds of words, and a real handover in there has to survive."""
    tx = sentences(24)
    out = label(tx, turns((0.0, 5.0, 0), (5.0, 20.0, 1)))
    assert handover_at(out) == 10, "both voices hold the floor long enough"


def test_a_stretch_too_short_to_judge_keeps_both_voices():
    """Two words against one is not evidence about who holds a sentence, and
    settling on it would erase a voice the model was sure about."""
    tx = sentences(3)
    out = label(tx, turns((0.0, 1.1, 0), (1.1, 5.0, 1)))
    assert {w.speaker for w in out.words} == {"Speaker 1", "Speaker 2"}
    assert handover_at(out) == 2, "the model's own boundary stands"


def test_labelling_never_moves_a_word_or_changes_its_time():
    tx = long_talk(words_per_segment=4)
    out = label(tx, turns((0.0, 5.0, 0), (5.0, 20.0, 1)))
    assert [(w.id, w.text, w.start, w.end) for w in out.words] == [
        (w.id, w.text, w.start, w.end) for w in tx.words
    ]


def test_renaming_applies_the_names_to_words_and_segments():
    from podcut.diarize import rename

    out = label(long_talk(), turns((0.0, 12.0, 0), (12.0, 30.0, 1)))
    shown = rename(out, {"1": "Dave"})
    assert {w.speaker for w in shown.words} == {"Dave", "Speaker 2"}
    assert {s.speaker for s in shown.segments} == {"Dave", "Speaker 2"}
    assert rename(out, None) is out


# -- an import must not fail over a label ----------------------------------
#
# Speaker labels are a bonus on top of the transcript. A missing model, an
# unreadable one, or a crash inside onnxruntime has to cost the labels and
# nothing else: 28 minutes of transcription must not be thrown away because
# the 36 MB of ONNX next to it would not load.


@pytest.fixture
def stub_words(monkeypatch):
    """A stub transcription, so these tests need no model and no audio."""
    import podcut.transcribe as transcribe_mod

    tx = sentences(6, 6, word_s=0.9, step=1.0)
    monkeypatch.setattr(transcribe_mod, "transcribe", lambda *a, **k: tx)
    return tx


def run_import(monkeypatch, diarizer, enabled=True):
    from podcut.config import DiarizeConfig, WhisperConfig
    from podcut.transcribe import transcribe_and_label
    import podcut.diarize as diarize_mod

    monkeypatch.setattr(diarize_mod, "diarize", diarizer)
    seen: list[float] = []
    out, note = transcribe_and_label(
        "nowhere.wav", WhisperConfig(), DiarizeConfig(enabled=enabled),
        progress=lambda frac, msg: seen.append(frac),
    )
    return out, note, seen


def test_labels_are_attached_when_the_model_is_there(stub_words, monkeypatch):
    out, note, seen = run_import(
        monkeypatch, lambda *a, **k: turns((0.0, 8.0, 0), (8.0, 12.0, 1))
    )
    assert note is None
    assert {w.speaker for w in out.words} == {"Speaker 1", "Speaker 2"}
    assert seen[-1] == 1.0


def test_missing_models_cost_the_labels_and_nothing_else(stub_words, monkeypatch):
    from podcut.diarize import DiarizationUnavailable

    def no_models(*a, **k):
        raise DiarizationUnavailable("speaker models are not in /nowhere")

    out, note, _ = run_import(monkeypatch, no_models)
    assert out is stub_words, "the transcript comes back untouched"
    assert "speaker models are not in" in note


def test_a_crash_in_the_model_costs_the_labels_and_nothing_else(
    stub_words, monkeypatch
):
    def explode(*a, **k):
        raise RuntimeError("onnxruntime fell over")

    out, note, _ = run_import(monkeypatch, explode)
    assert out is stub_words
    assert note == "speaker labels failed (RuntimeError: onnxruntime fell over)"


def test_turning_labelling_off_does_not_even_look_for_a_model(
    stub_words, monkeypatch
):
    def never(*a, **k):
        raise AssertionError("diarize must not be called when it is off")

    out, note, _ = run_import(monkeypatch, never, enabled=False)
    assert out is stub_words and note is None
