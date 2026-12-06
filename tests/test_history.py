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
