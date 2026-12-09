"""EDL -> cut-point conversion. The PRD calls this out as a required test area.

Reference geometry for the `t10` fixture is in tests/conftest.py.
"""

from __future__ import annotations

import numpy as np
import pytest

from podcut.cutpoints import (
    Interval,
    SpliceConfig,
    cut_bounds,
    cuts_to_intervals,
    edited_duration,
    keep_regions,
    merge_intervals,
    pad_interval,
    plan_removals,
    silence_trims,
    snap_to_quiet,
)
from podcut.edl import Cut
from podcut.envelope import Envelope

from .conftest import build_transcript, evenly_spaced

# No silence trimming, so these tests isolate the word-cut maths.
CFG = SpliceConfig(trim_silence=False, trim_edges=False)


def cut(start: int, end: int, reason: str = "filler", enabled: bool = True) -> Cut:
    return Cut.new(start, end, "ai", reason, enabled=enabled)


# ---------------------------------------------------------------------------
# bounds: the guarantee that a cut can never clip a kept word
# ---------------------------------------------------------------------------


def test_bounds_are_the_neighbouring_kept_words(t10):
    low, high = cut_bounds(cut(4, 5), t10)
    assert low == pytest.approx(2.4)   # word 3 ends
    assert high == pytest.approx(3.5)  # word 6 starts


def test_bounds_at_the_start_of_the_episode_use_zero(t10):
    low, high = cut_bounds(cut(1, 1), t10)
    assert low == 0.0
    assert high == pytest.approx(1.5)


def test_bounds_at_the_end_of_the_episode_use_the_duration(t10):
    low, high = cut_bounds(cut(10, 10), t10)
    assert low == pytest.approx(5.4)
    assert high == pytest.approx(7.0)


# ---------------------------------------------------------------------------
# padding
# ---------------------------------------------------------------------------


def test_padding_keeps_tail_after_previous_word_and_lead_in_before_next(t10):
    low, high = cut_bounds(cut(4, 5), t10)
    iv = pad_interval(low, high, CFG)
    assert iv.start == pytest.approx(2.4 + 0.060)   # tail_ms
    assert iv.end == pytest.approx(3.5 - 0.040)     # lead_in_ms


def test_padding_leaves_exactly_tail_plus_lead_in_between_kept_words(t10):
    """The audible gap at a join is tail + lead-in, by construction."""
    low, high = cut_bounds(cut(4, 5), t10)
    iv = pad_interval(low, high, CFG)
    gap_before = iv.start - low
    gap_after = high - iv.end
    assert gap_before + gap_after == pytest.approx(CFG.tail_s + CFG.lead_in_s)


def test_padding_scales_down_rather_than_inverting_in_a_tight_gap():
    """A 90ms gap cannot take 100ms of padding; it must not produce a negative cut."""
    iv = pad_interval(0.0, 0.090, CFG)
    assert iv is not None
    assert iv.start < iv.end
    assert iv.start >= 0.0 and iv.end <= 0.090
    # Both words keep some padding, in proportion.
    assert iv.start > 0.0
    assert iv.end < 0.090


def test_padding_returns_none_when_there_is_nothing_worth_cutting():
    assert pad_interval(0.0, 0.010, CFG) is None


def test_no_interval_is_ever_inverted():
    """Interval itself refuses to be built backwards."""
    with pytest.raises(ValueError):
        Interval(1.0, 0.5)


# ---------------------------------------------------------------------------
# snapping
# ---------------------------------------------------------------------------


def flat_envelope(level: float = 0.5, seconds: float = 10.0, hop_s: float = 0.005) -> Envelope:
    return Envelope(np.full(int(seconds / hop_s), level, dtype=np.float32), hop_s=hop_s)


def dip_envelope(dip_at_s: float, seconds: float = 10.0, hop_s: float = 0.005) -> Envelope:
    rms = np.full(int(seconds / hop_s), 0.5, dtype=np.float32)
    rms[int(dip_at_s / hop_s)] = 0.0
    return Envelope(rms, hop_s=hop_s)


def test_snap_moves_the_cut_point_to_the_quiet_spot():
    # Quiet moment 50ms after where padding put the point, inside the +-80ms window.
    env = dip_envelope(2.50)
    assert snap_to_quiet(2.46, 0.0, 10.0, env, 0.080) == pytest.approx(2.50, abs=0.006)


def test_snap_ignores_a_quiet_spot_outside_the_window():
    env = dip_envelope(3.00)
    assert snap_to_quiet(2.46, 0.0, 10.0, env, 0.080) == pytest.approx(2.46, abs=0.006)


def test_snap_never_crosses_its_bounds_into_a_kept_word():
    """A quiet moment inside the previous word must not drag the cut backwards."""
    env = dip_envelope(2.30)
    point = snap_to_quiet(2.46, low=2.40, high=3.46, envelope=env, window_s=0.300)
    assert point >= 2.40


def test_snap_with_no_envelope_only_clamps():
    assert snap_to_quiet(5.0, 1.0, 3.0, None, 0.080) == pytest.approx(3.0)
    assert snap_to_quiet(0.0, 1.0, 3.0, None, 0.080) == pytest.approx(1.0)


def test_snap_on_a_flat_envelope_stays_put():
    env = flat_envelope()
    assert snap_to_quiet(2.46, 0.0, 10.0, env, 0.080) == pytest.approx(2.46, abs=0.006)


def test_snapping_cannot_produce_a_cut_that_clips_speech(t10):
    """End to end: with a hostile envelope, cuts stay inside their bounds."""
    rng = np.random.default_rng(0)
    env = Envelope(rng.random(2000).astype(np.float32), hop_s=0.005)
    intervals, skipped = cuts_to_intervals([cut(4, 5)], t10, CFG, env)
    assert len(intervals) == 1
    low, high = cut_bounds(cut(4, 5), t10)
    assert intervals[0].start >= low
    assert intervals[0].end <= high


# ---------------------------------------------------------------------------
# cuts -> intervals
# ---------------------------------------------------------------------------


def test_single_word_cut(t10):
    intervals, skipped = cuts_to_intervals([cut(5, 5)], t10, CFG)
    assert skipped == []
    assert len(intervals) == 1
    assert intervals[0].start == pytest.approx(2.9 + 0.060)
    assert intervals[0].end == pytest.approx(3.5 - 0.040)


def test_disabled_cuts_are_ignored(t10):
    intervals, _ = cuts_to_intervals([cut(5, 5, enabled=False)], t10, CFG)
    assert intervals == []


def test_adjacent_cuts_become_one_interval(t10):
    """Cutting words 4 and 5 separately must give one join, not two."""
    intervals, _ = cuts_to_intervals([cut(4, 4), cut(5, 5)], t10, CFG)
    assert len(intervals) == 1
    assert intervals[0].start == pytest.approx(2.4 + 0.060)
    assert intervals[0].end == pytest.approx(3.5 - 0.040)


def test_overlapping_cuts_become_one_interval(t10):
    intervals, _ = cuts_to_intervals([cut(3, 5), cut(4, 7)], t10, CFG)
    assert len(intervals) == 1
    assert intervals[0].start == pytest.approx(1.9 + 0.060)   # after word 2
    assert intervals[0].end == pytest.approx(4.5 - 0.040)     # before word 8


def test_separate_cuts_stay_separate(t10):
    intervals, _ = cuts_to_intervals([cut(2, 2), cut(8, 8)], t10, CFG)
    assert len(intervals) == 2
    assert intervals[0].end < intervals[1].start


def test_intervals_come_back_in_order_regardless_of_input_order(t10):
    intervals, _ = cuts_to_intervals([cut(8, 8), cut(2, 2), cut(5, 5)], t10, CFG)
    starts = [i.start for i in intervals]
    assert starts == sorted(starts)


def test_a_cut_with_no_room_at_all_is_skipped_and_reported():
    """Neighbouring words only 15ms apart: there is nothing to remove, so say so.

    Skipping has to be reported rather than silent, or the exported audio would
    not match what the EDL (and the UI) says is being cut.
    """
    transcript = build_transcript(
        [("one", 1.0, 1.4), ("um", 1.405, 1.41), ("two", 1.415, 1.9)], duration=3.0
    )
    intervals, skipped = cuts_to_intervals([cut(2, 2)], transcript, CFG)
    assert intervals == []
    assert len(skipped) == 1
    assert "too small" in skipped[0][1] or "left after snapping" in skipped[0][1]


def test_a_cut_in_a_tight_gap_still_happens_with_scaled_padding():
    """A 90ms gap cannot take the full 100ms of padding, but is still cuttable.

    Padding scales down proportionally rather than the cut being refused, and
    the word still goes in one piece. The padding used to win here, leaving a
    20ms hole in the middle of a 30ms word and a fragment either side of it;
    the whole word goes now, because a boundary may not move inside the speech
    it was asked to remove.
    """
    transcript = build_transcript(
        [("one", 1.0, 1.4), ("um", 1.43, 1.46), ("two", 1.49, 1.9)], duration=3.0
    )
    intervals, skipped = cuts_to_intervals([cut(2, 2)], transcript, CFG)
    assert skipped == []
    assert len(intervals) == 1
    assert intervals[0].start <= 1.43 and intervals[0].end >= 1.46
    # Still inside the bounds, so neither neighbour is clipped.
    assert intervals[0].start >= 1.4
    assert intervals[0].end <= 1.49


def test_cutting_the_first_word_reaches_the_start_of_the_file(t10):
    intervals, _ = cuts_to_intervals([cut(1, 1)], t10, CFG)
    assert intervals[0].start == pytest.approx(0.060)


def test_cutting_the_last_word_reaches_the_end_of_the_file(t10):
    intervals, _ = cuts_to_intervals([cut(10, 10)], t10, CFG)
    assert intervals[0].end == pytest.approx(7.0 - 0.040)


# ---------------------------------------------------------------------------
# silence trimming
# ---------------------------------------------------------------------------


def test_a_long_pause_is_shortened_not_removed():
    transcript = build_transcript(
        [("one", 1.0, 1.4), ("two", 5.4, 5.8)], duration=6.0
    )
    cfg = SpliceConfig(max_pause_s=1.2, target_pause_s=0.7, trim_edges=False)
    trims = silence_trims(transcript, cfg)
    assert len(trims) == 1
    gap = 5.4 - 1.4                      # 4.0s
    assert trims[0].duration == pytest.approx(gap - 0.7)
    # Removed from the middle, so the breath at each end survives.
    assert trims[0].start > 1.4
    assert trims[0].end < 5.4
    assert (trims[0].start - 1.4) == pytest.approx(5.4 - trims[0].end)


def test_a_pause_under_the_threshold_is_left_alone():
    transcript = build_transcript([("one", 1.0, 1.4), ("two", 2.4, 2.8)], duration=3.0)
    cfg = SpliceConfig(max_pause_s=1.2, target_pause_s=0.7, trim_edges=False)
    assert silence_trims(transcript, cfg) == []


def test_silence_trimming_can_be_turned_off():
    transcript = build_transcript([("one", 1.0, 1.4), ("two", 9.4, 9.8)], duration=10.0)
    cfg = SpliceConfig(trim_silence=False)
    assert silence_trims(transcript, cfg) == []


def test_dead_air_at_the_edges_is_trimmed_to_the_edge_limit():
    transcript = build_transcript([("one", 4.0, 4.4)], duration=10.0)
    cfg = SpliceConfig(trim_edges=True, max_edge_silence_s=0.5)
    trims = silence_trims(transcript, cfg)
    assert len(trims) == 2
    _, regions, _ = plan_removals([], transcript, cfg)
    kept = sum(r.duration for r in regions)
    # 0.4s of speech plus 0.5s either side.
    assert kept == pytest.approx(0.4 + 1.0, abs=0.01)


# ---------------------------------------------------------------------------
# interval algebra
# ---------------------------------------------------------------------------


def test_merge_intervals_fuses_overlaps_and_sorts():
    merged = merge_intervals([Interval(2, 3), Interval(0, 1), Interval(0.5, 2.5)])
    assert merged == [Interval(0, 3)]


def test_merge_intervals_keeps_disjoint_spans():
    merged = merge_intervals([Interval(0, 1), Interval(2, 3)])
    assert merged == [Interval(0, 1), Interval(2, 3)]


def test_keep_regions_is_the_complement():
    regions = keep_regions([Interval(2, 3)], duration=10)
    assert regions == [Interval(0, 2), Interval(3, 10)]


def test_keep_regions_with_nothing_removed_is_the_whole_file():
    assert keep_regions([], duration=10) == [Interval(0, 10)]


def test_keep_regions_handles_a_removal_at_each_edge():
    regions = keep_regions([Interval(0, 1), Interval(9, 10)], duration=10)
    assert regions == [Interval(1, 9)]


def test_keep_regions_clamps_removals_to_the_file():
    regions = keep_regions([Interval(-5, 1), Interval(9, 99)], duration=10)
    assert regions == [Interval(1, 9)]


def test_removing_everything_leaves_no_regions():
    assert keep_regions([Interval(0, 10)], duration=10) == []


# ---------------------------------------------------------------------------
# duration accounting
# ---------------------------------------------------------------------------


def test_edited_duration_accounts_for_the_crossfade_bridges():
    cfg = SpliceConfig(crossfade_ms=15.0)
    regions = [Interval(0, 10), Interval(12, 20), Interval(25, 30)]
    # 10 + 8 + 5 of audio, plus two joins' worth of bridge.
    assert edited_duration(regions, cfg) == pytest.approx(23 + 2 * 0.015)


def test_edited_duration_of_an_unedited_file_is_its_length():
    cfg = SpliceConfig()
    assert edited_duration([Interval(0, 42)], cfg) == pytest.approx(42)


def test_edited_duration_of_nothing_is_zero():
    assert edited_duration([], SpliceConfig()) == 0.0


# ---------------------------------------------------------------------------
# the whole plan
# ---------------------------------------------------------------------------


def test_plan_removals_combines_word_cuts_and_pause_trims():
    spec = evenly_spaced(5)
    # Insert a 3s pause between words 3 and 4 by pushing the last two later.
    spec = spec[:3] + [(t, s + 3.0, e + 3.0) for (t, s, e) in spec[3:]]
    transcript = build_transcript(spec, duration=10.0)
    cfg = SpliceConfig(max_pause_s=1.2, target_pause_s=0.7, trim_edges=False)

    removals, regions, skipped = plan_removals([cut(2, 2)], transcript, cfg)
    assert skipped == []
    # One removal for the word, one for the over-long pause.
    assert len(removals) == 2
    assert keep_regions(removals, transcript.duration) == regions
    assert sum(r.duration for r in regions) < transcript.duration


def test_plan_removals_with_an_empty_edl_changes_nothing():
    transcript = build_transcript(evenly_spaced(5), duration=10.0)
    cfg = SpliceConfig(trim_silence=False, trim_edges=False)
    removals, regions, skipped = plan_removals([], transcript, cfg)
    assert removals == []
    assert regions == [Interval(0.0, 10.0)]
    assert skipped == []


def test_the_edge_limit_is_independent_of_the_pause_target():
    """Regression: the edge threshold must not be inferred from the target value.

    With max_edge_silence_s set equal to target_pause_s, edge trimming used to
    fall back to the 1.2s pause threshold and leave 1.0s of dead air in place.
    """
    transcript = build_transcript([("one", 1.0, 1.4)], duration=3.0)
    cfg = SpliceConfig(
        trim_edges=True, max_edge_silence_s=0.7, max_pause_s=1.2, target_pause_s=0.7
    )
    trims = silence_trims(transcript, cfg)
    assert len(trims) == 2
    _, regions, _ = plan_removals([], transcript, cfg)
    kept = sum(r.duration for r in regions)
    assert kept == pytest.approx(0.4 + 2 * 0.7, abs=0.01)


def test_a_wider_snap_window_never_skips_more_cuts():
    """Regression: snapping must not shrink a cut out of existence.

    Snapping moves the start later and the end earlier, so a wide window used
    to leave less than min_cut and the cut was dropped -- meaning a WIDER
    window skipped MORE cuts. It now falls back to the unsnapped points, so a
    cut is made at a slightly louder point rather than not at all.
    """
    transcript = build_transcript(evenly_spaced(10), duration=7.0)
    # An envelope whose quietest moments sit just inside each padded endpoint,
    # pulling the two points towards each other.
    rms = np.full(2000, 0.8, dtype=np.float32)
    env = Envelope(rms, hop_s=0.005)
    env.rms[int(3.20 / 0.005)] = 0.0   # just after the padded start
    env.rms[int(3.25 / 0.005)] = 0.0   # just before the padded end

    counts = []
    for window in (20.0, 80.0, 200.0, 400.0):
        cfg = SpliceConfig(trim_silence=False, trim_edges=False, snap_window_ms=window)
        intervals, skipped = cuts_to_intervals([cut(5, 5)], transcript, cfg, env)
        counts.append(len(skipped))
        assert len(intervals) == 1, f"cut lost at window={window}"

    assert counts == [0, 0, 0, 0]


def test_a_cut_is_still_skipped_when_padding_alone_cannot_fit():
    """The fallback must not resurrect a cut there is genuinely no room for."""
    transcript = build_transcript(
        [("one", 1.0, 1.4), ("um", 1.405, 1.41), ("two", 1.415, 1.9)], duration=3.0
    )
    cfg = SpliceConfig(trim_silence=False, trim_edges=False, snap_window_ms=400.0)
    intervals, skipped = cuts_to_intervals([cut(2, 2)], transcript, cfg, None)
    assert intervals == []
    assert len(skipped) == 1


def test_silence_trims_snap_into_the_quiet_part_of_the_pause():
    """Regression: pause trims used to splice blindly through breaths.

    Word cuts were snapped to a quiet point but silence trims were not, which
    made them the worst joins in a real episode. A pause is not digital
    silence -- it holds breath and room tone.
    """
    transcript = build_transcript([("one", 1.0, 1.4), ("two", 5.4, 5.8)], duration=7.0)
    cfg = SpliceConfig(max_pause_s=1.2, target_pause_s=0.7, trim_edges=False,
                       snap_window_ms=250.0)

    # A breath in the middle of the pause (where the unsnapped trim would land)
    # and a genuinely quiet stretch slightly later.
    rms = np.full(1400, 0.02, dtype=np.float32)
    env = Envelope(rms, hop_s=0.005)
    for t_s in (3.30, 3.40, 3.50):                 # the "breath"
        env.rms[int(t_s / 0.005)] = 0.30
    env.rms[int(3.62 / 0.005)] = 0.0               # the quiet spot

    unsnapped = silence_trims(transcript, cfg, None)
    snapped = silence_trims(transcript, cfg, env)

    assert len(unsnapped) == len(snapped) == 1
    # The snapped trim should start somewhere quieter than the raw midpoint.
    assert env.level_at(snapped[0].start) <= env.level_at(unsnapped[0].start)
    # And it must stay strictly inside the pause: no speech touched.
    assert snapped[0].start >= 1.4
    assert snapped[0].end <= 5.4


def test_a_snapped_silence_trim_still_shortens_the_pause():
    transcript = build_transcript([("one", 1.0, 1.4), ("two", 5.4, 5.8)], duration=7.0)
    cfg = SpliceConfig(max_pause_s=1.2, target_pause_s=0.7, trim_edges=False)
    env = Envelope(np.full(1400, 0.01, dtype=np.float32), hop_s=0.005)
    trims = silence_trims(transcript, cfg, env)
    _, regions, _ = plan_removals([], transcript, cfg, env)
    kept = sum(r.duration for r in regions)
    assert kept < transcript.duration
    assert trims[0].duration > 0


# ------------------------------------------------- snapping may only widen
#
# The snap looks for a quiet moment within +/-snap_window_ms of each boundary.
# A short word fits entirely inside that window, so the quietest moment near
# the START of a cut is the silence AFTER the word. The start used to snap
# there, sliding the cut off the thing it was asked to remove while the review
# screen went on showing the word struck through. Caught on a real episode:
# "what?" at 20.16-20.48 planned as a removal of 20.47-20.63.


def speech_envelope(words, seconds: float = 10.0, hop_s: float = 0.005) -> Envelope:
    """Loud where the words are, quiet in between -- like real speech."""
    rms = np.full(int(seconds / hop_s), 0.01, dtype=np.float32)
    for _, start, end in words:
        rms[int(start / hop_s):int(end / hop_s)] = 1.0
    return Envelope(rms, hop_s=hop_s)


def test_snapping_never_slides_a_cut_off_a_short_word():
    words = [("and", 1.00, 1.12), ("what", 1.16, 1.48), ("what", 1.64, 1.92)]
    transcript = build_transcript(words, duration=10.0)
    intervals, skipped = cuts_to_intervals(
        [cut(2, 2)], transcript, CFG, speech_envelope(words)
    )
    assert skipped == []
    assert len(intervals) == 1
    # The whole word goes, not the silence beside it.
    assert intervals[0].start <= 1.16, "start snapped past the word"
    assert intervals[0].end >= 1.48, "end snapped back inside the word"


def test_snapping_still_widens_into_the_surrounding_pause():
    """The point of snapping is intact: the boundaries sit in the quiet."""
    words = [("one", 1.00, 1.40), ("um", 1.80, 2.05), ("two", 2.45, 2.90)]
    transcript = build_transcript(words, duration=10.0)
    intervals, _ = cuts_to_intervals(
        [cut(2, 2)], transcript, CFG, speech_envelope(words)
    )
    start, end = intervals[0].start, intervals[0].end
    assert start <= 1.80 and end >= 2.05       # covers the word
    assert start > 1.40 and end < 2.45         # does not touch the neighbours


def test_a_boundary_may_not_cross_into_a_kept_word():
    """The hard bound still wins over covering the speech."""
    words = [("one", 1.00, 1.40), ("um", 1.40, 1.70), ("two", 1.70, 2.10)]
    transcript = build_transcript(words, duration=10.0)
    intervals, _ = cuts_to_intervals(
        [cut(2, 2)], transcript, CFG, speech_envelope(words)
    )
    assert intervals[0].start >= 1.40 and intervals[0].end <= 1.70


# ---------------------------------------------------------------------------
# edges placed by hand
#
# A word boundary is often not a clean place to splice: the end of one word and
# the start of the next are one sound, and no millisecond in there is right.
# When he drags an edge, the maths stops guessing and does as it is told.


def hand_fixture():
    from .conftest import build_transcript, evenly_spaced

    return build_transcript(evenly_spaced(10), duration=12.0)


def test_a_hand_set_edge_is_used_exactly_as_given():
    from podcut.cutpoints import SpliceConfig, cuts_to_intervals
    from podcut.edl import Cut

    tr = hand_fixture()
    cut = Cut.new(4, 5, "user", "other", start_at=3.21, end_at=4.37)
    intervals, skipped = cuts_to_intervals([cut], tr, SpliceConfig())
    assert skipped == []
    assert intervals[0].start == pytest.approx(3.21)
    assert intervals[0].end == pytest.approx(4.37)


def test_only_the_edge_he_moved_is_taken_over():
    """He drags one handle; the other stays wherever the maths put it."""
    from podcut.cutpoints import SpliceConfig, cuts_to_intervals
    from podcut.edl import Cut

    tr = hand_fixture()
    cfg = SpliceConfig()
    auto, _ = cuts_to_intervals([Cut.new(4, 5, "user", "other")], tr, cfg)
    one, _ = cuts_to_intervals(
        [Cut.new(4, 5, "user", "other", start_at=3.21)], tr, cfg)
    assert one[0].start == pytest.approx(3.21)
    assert one[0].end == pytest.approx(auto[0].end)


def test_a_hand_set_edge_may_cross_into_a_word_being_kept():
    """The whole reason to drag an edge is that the clean join is inside the
    next word. Refusing to cross would refuse the feature."""
    from podcut.cutpoints import SpliceConfig, cut_bounds, cuts_to_intervals
    from podcut.edl import Cut

    tr = hand_fixture()
    low, high = cut_bounds(Cut.new(4, 5, "user", "other"), tr)
    cut = Cut.new(4, 5, "user", "other", start_at=low - 0.15, end_at=high + 0.15)
    intervals, skipped = cuts_to_intervals([cut], tr, SpliceConfig())
    assert skipped == []
    assert intervals[0].start < low
    assert intervals[0].end > high


def test_a_hand_set_edge_is_held_inside_the_episode():
    from podcut.cutpoints import SpliceConfig, cuts_to_intervals
    from podcut.edl import Cut

    tr = hand_fixture()
    cut = Cut.new(4, 5, "user", "other", start_at=-5.0, end_at=999.0)
    intervals, _ = cuts_to_intervals([cut], tr, SpliceConfig())
    assert intervals[0].start == pytest.approx(0.0)
    assert intervals[0].end == pytest.approx(tr.duration)


def test_asking_for_the_automatic_edges_ignores_the_hand_set_ones():
    """What the panel shows as "automatic", and what going back restores."""
    from podcut.cutpoints import SpliceConfig, edges_for
    from podcut.edl import Cut

    tr = hand_fixture()
    cfg = SpliceConfig()
    plain = edges_for(Cut.new(4, 5, "user", "other"), tr, cfg)
    moved = Cut.new(4, 5, "user", "other", start_at=3.21, end_at=4.37)
    assert edges_for(moved, tr, cfg, by_hand=False) == plain
    assert edges_for(moved, tr, cfg) == (3.21, 4.37)
