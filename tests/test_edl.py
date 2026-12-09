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


# -- the regions pass -------------------------------------------------------
#
# The word-level pass is accurate but splices mid-phrase: on the 70-minute
# episode 177 of its 186 cuts had no pause on either side, which is what made
# the export sound choppy. The regions pass exists to cut whole passages, and
# these are the rules that make its splices land in a pause rather than
# between two coarticulated words.


def speech(text: str, word_s: float = 0.4, gap_s: float = 0.1):
    """A transcript from a sentence of prose, contiguous in time."""
    from .conftest import build_transcript

    spec, t = [], 1.0
    for word in text.split():
        spec.append((word, t, t + word_s))
        t += word_s + gap_s
    return build_transcript(spec, words_per_segment=6)


# Three sentences: 4 words, then 14, then 4. The middle one is longer than
# MIN_REGION_WORDS so that widening has something it is allowed to keep.
SENTENCES = " ".join(
    ["w1 w2 w3 w4."]
    + [" ".join(f"w{i}" for i in range(5, 18)) + " w18."]
    + ["w19 w20 w21 w22."]
)


def test_a_region_is_widened_to_whole_sentences():
    """Widening is what puts the join in the pause at the end of a sentence."""
    from podcut.edl import validate_cuts

    tx = speech(SENTENCES)
    # The model names the middle of the second sentence, words 7 to 9.
    accepted, rejected = validate_cuts(
        [{"start_word_id": 8, "end_word_id": 10, "reason": "tangent", "note": "x"}],
        tx, 180.0, mode="regions",
    )
    assert rejected == []
    assert len(accepted) == 1
    # Widened out to the whole middle sentence, ids 5..18.
    assert (accepted[0].start_word_id, accepted[0].end_word_id) == (5, 18)


def test_a_region_too_short_to_be_a_passage_is_refused():
    """A three-word region would splice mid-phrase, which is the thing the
    regions pass exists to avoid -- so the floor is enforced, not requested."""
    from podcut.edl import validate_cuts

    tx = speech(SENTENCES)
    accepted, rejected = validate_cuts(
        [{"start_word_id": 1, "end_word_id": 2, "reason": "tangent", "note": "x"}],
        tx, 180.0, mode="regions",
    )
    assert accepted == []
    assert [r.code for r in rejected] == ["too_small"]


def test_a_filler_reason_is_not_accepted_from_the_regions_pass():
    from podcut.edl import validate_cuts

    tx = speech(SENTENCES)
    accepted, rejected = validate_cuts(
        [{"start_word_id": 5, "end_word_id": 18, "reason": "filler", "note": "x"}],
        tx, 180.0, mode="regions",
    )
    assert accepted == []
    assert [r.code for r in rejected] == ["bad_reason"]


def test_the_user_s_own_instruction_still_gets_through_the_regions_pass():
    """"Cut the bit about the tickets" is a passage reason whoever said it."""
    from podcut.edl import validate_cuts

    tx = speech(SENTENCES)
    accepted, _ = validate_cuts(
        [{"start_word_id": 5, "end_word_id": 18, "reason": "instruction", "note": "x"}],
        tx, 180.0, mode="regions",
    )
    assert len(accepted) == 1


def test_which_pass_a_cut_came_from_is_read_off_its_reason():
    """Not stored as a field, so every EDL written before the two passes
    existed still loads and still groups correctly."""
    from podcut.edl import Cut, is_tidy

    assert is_tidy(Cut.new(1, 1, "ai", "filler"))
    assert is_tidy(Cut.new(1, 1, "ai", "retake"))
    assert not is_tidy(Cut.new(1, 9, "ai", "tangent"))
    assert not is_tidy(Cut.new(1, 9, "ai", "digression"))


# ---------------------------------------------------------------------------
# a suggestion is not a cut
#
# The passage pass proposes; it does not act. Dropping a minute of someone's
# episode on the model's word is too big a thing to do unasked, so a region
# arrives marked and removes nothing until he says yes.


def test_a_suggested_region_removes_nothing_until_it_is_accepted():
    from podcut.edl import validate_cuts

    tx = speech(SENTENCES)
    accepted, _ = validate_cuts(
        [{"start_word_id": 5, "end_word_id": 18, "reason": "tangent", "note": "x"}],
        tx, 180.0, mode="regions",
    )
    assert accepted[0].proposed is True
    assert accepted[0].enabled is False


def test_the_filler_pass_still_applies_itself():
    """He pressed that button, and one button puts the whole group back."""
    from podcut.edl import validate_cuts

    tx = speech(SENTENCES)
    accepted, _ = validate_cuts(
        [{"start_word_id": 6, "end_word_id": 6, "reason": "filler", "note": "uh"}],
        tx, 180.0, mode="tidy",
    )
    assert accepted[0].proposed is False
    assert accepted[0].enabled is True


def test_a_region_the_user_asked_for_is_still_a_suggestion():
    """He asked for the subject to go, not for this exact passage: the
    boundaries are still the model's guess, so he still gets to hear them."""
    from podcut.edl import validate_cuts

    tx = speech(SENTENCES)
    accepted, _ = validate_cuts(
        [{"start_word_id": 5, "end_word_id": 18, "reason": "instruction"}],
        tx, 180.0, mode="regions",
    )
    assert accepted[0].proposed is True


def test_answering_a_suggestion_either_way_settles_it():
    """A suggestion he turned down must not come back asking again."""
    from podcut.edl import Cut, EDL

    for answer in (True, False):
        cut = Cut.new(1, 4, "ai", "tangent", enabled=False, proposed=True)
        edl = EDL(cuts=[cut])
        assert edl.set_enabled(cut.id, answer)
        assert edl.cuts[0].proposed is False
        assert edl.cuts[0].enabled is answer


def test_an_edl_written_before_suggestions_existed_loads_as_decided():
    from podcut.edl import Cut

    old = {"id": "abc", "start_word_id": 1, "end_word_id": 2,
           "source": "ai", "reason": "filler", "enabled": True}
    assert Cut.from_dict(old).proposed is False


def test_a_suggestion_survives_a_round_trip_through_json(tmp_path):
    from podcut.edl import Cut, EDL

    edl = EDL(cuts=[Cut.new(1, 4, "ai", "tangent", enabled=False, proposed=True)])
    path = tmp_path / "edl.json"
    edl.save(path)
    assert EDL.load(path).cuts[0].proposed is True


def test_merging_never_silently_stops_cutting_what_he_cut():
    """A suggestion next to his own cut must not switch his cut off."""
    from podcut.edl import Cut, merge_overlapping

    tx = speech(SENTENCES)
    sugg = Cut.new(5, 12, "ai", "tangent", enabled=False, proposed=True)
    mine = Cut.new(13, 18, "user", "other")
    merged = merge_overlapping([sugg, mine], tx)
    assert len(merged) == 1
    assert merged[0].enabled is True
    # And it is no longer a question: half of it is already his decision.
    assert merged[0].proposed is False
