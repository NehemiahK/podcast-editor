"""EDL bookkeeping: merging, enabling, and round-tripping to disk."""

from __future__ import annotations

import json

from podcut.edl import EDL, Cut, merge_overlapping, sort_cuts

from .conftest import build_transcript, evenly_spaced


def t10():
    return build_transcript(evenly_spaced(10), duration=7.0)


def cut(a, b, source="ai", reason="filler", note="", enabled=True):
    return Cut.new(a, b, source, reason, note, enabled)


def test_cuts_sort_into_reading_order():
    transcript = t10()
    ordered = sort_cuts([cut(7, 7), cut(2, 2), cut(5, 5)], transcript)
    assert [c.start_word_id for c in ordered] == [2, 5, 7]


def test_adjacent_cuts_merge_into_one():
    merged = merge_overlapping([cut(3, 3), cut(4, 4)], t10())
    assert len(merged) == 1
    assert (merged[0].start_word_id, merged[0].end_word_id) == (3, 4)


def test_overlapping_cuts_merge_to_the_outer_bounds():
    merged = merge_overlapping([cut(3, 6), cut(5, 8)], t10())
    assert len(merged) == 1
    assert (merged[0].start_word_id, merged[0].end_word_id) == (3, 8)


def test_a_cut_contained_in_another_is_absorbed():
    merged = merge_overlapping([cut(2, 9), cut(4, 5)], t10())
    assert len(merged) == 1
    assert (merged[0].start_word_id, merged[0].end_word_id) == (2, 9)


def test_cuts_with_a_word_between_them_stay_separate():
    merged = merge_overlapping([cut(2, 3), cut(5, 6)], t10())
    assert len(merged) == 2


def test_merging_keeps_a_user_cut_attributed_to_the_user():
    """A merged cut must never be presented as purely the AI's suggestion."""
    merged = merge_overlapping([cut(3, 4, source="ai"), cut(4, 5, source="user")], t10())
    assert merged[0].source == "user"


def test_merging_joins_the_notes():
    merged = merge_overlapping(
        [cut(3, 3, note="filler 'um'"), cut(4, 4, note="false start")], t10()
    )
    assert "um" in merged[0].note and "false start" in merged[0].note


def test_merging_does_not_repeat_an_identical_note():
    merged = merge_overlapping([cut(3, 3, note="um"), cut(4, 4, note="um")], t10())
    assert merged[0].note == "um"


def test_merging_drops_cuts_whose_words_are_gone():
    """Defensive: an EDL referring to a re-transcribed file should not crash."""
    merged = merge_overlapping([cut(3, 3), cut(9999, 9999)], t10())
    assert len(merged) == 1


def test_disabling_a_cut_leaves_it_in_the_edl():
    """Restoring a cut must be reversible, so nothing is deleted on toggle."""
    edl = EDL(cuts=[cut(3, 3)])
    assert edl.set_enabled(edl.cuts[0].id, False) is True
    assert len(edl.cuts) == 1
    assert edl.enabled == []
    edl.set_enabled(edl.cuts[0].id, True)
    assert len(edl.enabled) == 1


def test_disabling_an_unknown_cut_reports_failure():
    assert EDL(cuts=[]).set_enabled("nope", False) is False


def test_the_edl_round_trips_through_json(tmp_path):
    edl = EDL(cuts=[cut(3, 4, note="um", enabled=False), cut(7, 7, source="user")])
    path = tmp_path / "edl.json"
    edl.save(path)
    back = EDL.load(path)
    assert [c.to_dict() for c in back.cuts] == [c.to_dict() for c in edl.cuts]


def test_loading_a_missing_edl_gives_an_empty_one(tmp_path):
    assert EDL.load(tmp_path / "nope.json").cuts == []


def test_the_transcript_round_trips_through_json(tmp_path):
    transcript = t10()
    path = tmp_path / "transcript.json"
    transcript.save(path)
    from podcut.transcript import Transcript

    back = Transcript.load(path)
    assert back.n_words == transcript.n_words
    assert back.duration == transcript.duration
    assert back.word(5).text == transcript.word(5).text
    assert back.format_lines() == transcript.format_lines()


def test_format_lines_numbers_every_word():
    transcript = build_transcript([("so", 1.0, 1.2), ("um", 1.3, 1.4)], duration=3.0)
    assert transcript.format_lines() == "[1] so [2] um"


def test_format_lines_can_be_limited_to_a_window():
    transcript = build_transcript(evenly_spaced(10), duration=7.0)
    text = transcript.format_lines(4, 6)
    shown = {int(tok[1:-1]) for tok in text.split() if tok.startswith("[")}
    assert shown == {4, 5, 6}
