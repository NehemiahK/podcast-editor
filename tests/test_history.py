"""Undo/redo over the EDL."""

from __future__ import annotations

from podcut.edl import EDL, Cut
from podcut.history import EditHistory

from .conftest import build_transcript, evenly_spaced


def t10():
    return build_transcript(evenly_spaced(10), duration=7.0)


def test_a_fresh_history_has_nothing_to_undo():
    h = EditHistory(EDL(cuts=[]))
    assert not h.can_undo and not h.can_redo
    assert h.undo() is None and h.redo() is None


def test_a_manual_cut_can_be_undone():
    tr = t10()
    h = EditHistory(EDL(cuts=[]))
    h.add_manual_cut(3, 5, tr)
    assert len(h.edl.cuts) == 1
    assert h.can_undo

    h.undo()
    assert h.edl.cuts == []
    assert h.can_redo

    h.redo()
    assert len(h.edl.cuts) == 1


def test_a_manual_cut_uses_the_selected_span():
    tr = t10()
    h = EditHistory(EDL(cuts=[]))
    cut = h.add_manual_cut(3, 5, tr)
    assert (cut.start_word_id, cut.end_word_id) == (3, 5)
    assert cut.source == "user"


def test_a_backwards_selection_is_normalised():
    """Dragging right-to-left must cut the same span."""
    tr = t10()
    h = EditHistory(EDL(cuts=[]))
    cut = h.add_manual_cut(5, 3, tr)
    assert (cut.start_word_id, cut.end_word_id) == (3, 5)


def test_a_selection_outside_the_transcript_is_refused():
    import pytest

    h = EditHistory(EDL(cuts=[]))
    with pytest.raises(ValueError):
        h.add_manual_cut(1, 9999, t10())


def test_restoring_a_cut_keeps_it_in_the_edl_and_is_undoable():
    tr = t10()
    original = Cut.new(3, 3, "ai", "filler", "um")
    h = EditHistory(EDL(cuts=[original]))

    assert h.set_enabled(original.id, False, tr) is True
    assert len(h.edl.cuts) == 1
    assert h.edl.enabled == []

    h.undo()
    assert len(h.edl.enabled) == 1


def test_restoring_an_unknown_cut_reports_failure_and_records_nothing():
    h = EditHistory(EDL(cuts=[]))
    assert h.set_enabled("nope", False, t10()) is False
    assert not h.can_undo


def test_undo_labels_describe_the_edit():
    tr = t10()
    h = EditHistory(EDL(cuts=[]))
    h.add_manual_cut(3, 4, tr)
    assert h.undo_label is not None
    assert "w3" in h.undo_label


def test_a_new_edit_clears_the_redo_stack():
    """Standard editor behaviour: you cannot redo onto a diverged history."""
    tr = t10()
    h = EditHistory(EDL(cuts=[]))
    h.add_manual_cut(3, 3, tr)
    h.undo()
    assert h.can_redo

    h.add_manual_cut(7, 7, tr)
    assert not h.can_redo


def test_many_edits_undo_in_reverse_order():
    tr = t10()
    h = EditHistory(EDL(cuts=[]))
    h.add_manual_cut(2, 2, tr)
    h.add_manual_cut(5, 5, tr)
    h.add_manual_cut(8, 8, tr)
    assert len(h.edl.cuts) == 3

    h.undo()
    assert {c.start_word_id for c in h.edl.cuts} == {2, 5}
    h.undo()
    assert {c.start_word_id for c in h.edl.cuts} == {2}
    h.undo()
    assert h.edl.cuts == []
    assert not h.can_undo


def test_a_manual_cut_absorbs_an_overlapping_one():
    tr = t10()
    h = EditHistory(EDL(cuts=[Cut.new(4, 4, "ai", "filler", "um")]))
    h.add_manual_cut(3, 6, tr)
    assert len(h.edl.cuts) == 1
    assert (h.edl.cuts[0].start_word_id, h.edl.cuts[0].end_word_id) == (3, 6)


def test_cutting_over_a_restored_cut_re_enables_that_span():
    """The user's explicit selection wins over an earlier restore."""
    tr = t10()
    disabled = Cut.new(4, 4, "ai", "filler", "um", enabled=False)
    h = EditHistory(EDL(cuts=[disabled]))
    h.add_manual_cut(3, 6, tr)
    assert len(h.edl.enabled) == 1


def test_an_ai_pass_keeps_the_users_own_cuts():
    tr = t10()
    mine = Cut.new(9, 9, "user", "other", "by hand")
    h = EditHistory(EDL(cuts=[mine, Cut.new(2, 2, "ai", "filler", "old")]))
    h.replace_ai_cuts([Cut.new(5, 5, "ai", "filler", "new")], tr)

    starts = {c.start_word_id for c in h.edl.cuts}
    assert 9 in starts            # mine survived
    assert 5 in starts            # the new suggestion
    assert 2 not in starts        # the stale suggestion went


def test_an_ai_pass_is_undoable_in_one_step():
    tr = t10()
    h = EditHistory(EDL(cuts=[]))
    h.replace_ai_cuts(
        [Cut.new(2, 2, "ai", "filler", "a"), Cut.new(5, 5, "ai", "filler", "b")], tr
    )
    assert len(h.edl.cuts) == 2
    h.undo()
    assert h.edl.cuts == []


def test_restore_all_disables_everything_and_is_undoable():
    tr = t10()
    h = EditHistory(EDL(cuts=[Cut.new(2, 2, "ai", "filler", "a"),
                             Cut.new(5, 5, "ai", "filler", "b")]))
    h.restore_all(tr)
    assert h.edl.enabled == []
    assert len(h.edl.cuts) == 2
    h.undo()
    assert len(h.edl.enabled) == 2


def test_the_history_is_capped_but_still_undoes():
    tr = t10()
    h = EditHistory(EDL(cuts=[]), limit=3)
    for wid in (2, 3, 4, 5, 6):
        h.set_enabled("nope", False, tr)       # no-ops, record nothing
        h.add_manual_cut(wid, wid, tr)
    assert len(h._past) == 3
    for _ in range(3):
        assert h.undo() is not None
    assert not h.can_undo


def test_a_snapshot_is_not_mutated_by_later_edits():
    """Cuts are frozen, so a stored snapshot cannot drift."""
    tr = t10()
    h = EditHistory(EDL(cuts=[]))
    h.add_manual_cut(3, 3, tr)
    before = list(h.edl.cuts)
    h.set_enabled(before[0].id, False, tr)
    h.undo()
    assert h.edl.cuts[0].enabled is True


# -- the two passes ---------------------------------------------------------
#
# The word-level pass is accurate but splices mid-phrase, so it is off by
# default and switched as a group. The regions pass proposes whole passages.
# They answer different questions, so neither may discard the other's work.


def two_passes(transcript):
    """An EDL holding one cut from each pass, plus one of the user's own."""
    from podcut.edl import EDL, Cut
    from podcut.history import EditHistory

    return EditHistory(EDL(cuts=[
        Cut.new(1, 1, "ai", "filler", "um"),
        Cut.new(3, 6, "ai", "tangent", "a tangent about tickets"),
        Cut.new(8, 9, "user", "other", "mine"),
    ]))


def test_the_filler_group_is_switched_as_one_undo_step():
    history = two_passes(t10())
    assert history.set_tidy_enabled(False) == 1
    by_reason = {c.reason: c for c in history.edl.cuts}
    assert by_reason["filler"].enabled is False
    assert by_reason["tangent"].enabled is True, "the passage cut is untouched"
    assert by_reason["other"].enabled is True, "his own cut is untouched"
    # One step, so one undo puts the whole group back.
    history.undo()
    assert {c.reason: c.enabled for c in history.edl.cuts}["filler"] is True


def test_the_filler_group_leaves_his_own_cuts_alone():
    """His own cuts are never AI suggestions, whatever reason they carry."""
    history = two_passes(t10())
    history.set_tidy_enabled(False)
    mine = next(c for c in history.edl.cuts if c.source == "user")
    assert mine.enabled is True


def test_running_one_pass_keeps_the_other_pass_s_suggestions():
    from podcut.edl import Cut

    history = two_passes(t10())
    fresh = [Cut.new(1, 1, "ai", "filler", "uh")]
    history.replace_ai_cuts(fresh, t10(), mode="tidy")
    reasons = sorted(c.reason for c in history.edl.cuts)
    assert "tangent" in reasons, "the regions pass's work survived a tidy run"
    assert "other" in reasons, "and so did his own cut"


def test_replacing_without_a_named_pass_still_clears_every_suggestion():
    """The old behaviour, kept for a plain re-run of everything."""
    history = two_passes(t10())
    history.replace_ai_cuts([], t10())
    assert [c.source for c in history.edl.cuts] == ["user"]


# ---------------------------------------------------------------------------
# answering a suggestion


def test_accepting_a_suggestion_is_one_undoable_decision():
    tr = t10()
    sugg = Cut.new(3, 6, "ai", "tangent", "a tangent", enabled=False, proposed=True)
    h = EditHistory(EDL(cuts=[sugg]))

    assert h.set_enabled(sugg.id, True, tr)
    assert h.edl.cuts[0].enabled is True
    assert h.edl.cuts[0].proposed is False

    h.undo()
    assert h.edl.cuts[0].enabled is False
    assert h.edl.cuts[0].proposed is True, "undo puts the question back"


def test_turning_a_suggestion_down_settles_it_for_good():
    tr = t10()
    sugg = Cut.new(3, 6, "ai", "tangent", "a tangent", enabled=False, proposed=True)
    h = EditHistory(EDL(cuts=[sugg]))

    assert h.set_enabled(sugg.id, False, tr)
    assert h.edl.cuts[0].enabled is False
    assert h.edl.cuts[0].proposed is False, "it must not keep asking"


def test_the_undo_label_for_a_suggestion_does_not_claim_a_restore():
    """"restore" would say something was taken away. Nothing was."""
    tr = t10()
    sugg = Cut.new(3, 6, "ai", "tangent", enabled=False, proposed=True)
    h = EditHistory(EDL(cuts=[sugg]))
    h.set_enabled(sugg.id, False, tr)
    assert h.undo_label.startswith("keep")

    h2 = EditHistory(EDL(cuts=[
        Cut.new(3, 6, "ai", "tangent", enabled=False, proposed=True),
    ]))
    h2.set_enabled(h2.edl.cuts[0].id, True, tr)
    assert h2.undo_label.startswith("cut")


def test_the_filler_group_does_not_answer_the_passage_suggestions():
    tr = t10()
    h = EditHistory(EDL(cuts=[
        Cut.new(1, 1, "ai", "filler", "um"),
        Cut.new(3, 6, "ai", "tangent", "x", enabled=False, proposed=True),
    ]))
    h.set_tidy_enabled(True)
    by_reason = {c.reason: c for c in h.edl.cuts}
    assert by_reason["tangent"].proposed is True
    assert by_reason["tangent"].enabled is False
