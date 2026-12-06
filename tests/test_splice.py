"""Rendering: the kept audio must survive verbatim, and the joins must be smooth."""

from __future__ import annotations

import numpy as np
import pytest

from podcut.cutpoints import Interval, SpliceConfig, keep_regions
from podcut.envelope import Envelope
from podcut.splice import _equal_power_ramps, join_times, montage, render

SR = 1000  # 1 sample per ms keeps the arithmetic readable


def ramp_signal(n: int) -> np.ndarray:
    """0, 1, 2, ... so any sample can be traced back to its original index."""
    return np.arange(n, dtype=np.float32)


def test_no_cuts_returns_the_audio_unchanged():
    cfg = SpliceConfig(crossfade_ms=15)
    samples = ramp_signal(1000)
    out = render(samples, SR, [Interval(0, 1.0)], cfg)
    assert np.array_equal(out, samples)


def test_no_regions_returns_nothing():
    out = render(ramp_signal(1000), SR, [], SpliceConfig())
    assert len(out) == 0


def test_kept_audio_survives_verbatim():
    """Every sample inside a kept region must appear untouched in the output.

    This is the property that makes "the AI only decides what to cut" true: the
    crossfade is built from discarded audio, so nothing we meant to keep is
    attenuated.
    """
    cfg = SpliceConfig(crossfade_ms=10)
    samples = ramp_signal(1000)
    regions = [Interval(0.0, 0.300), Interval(0.600, 1.000)]
    out = render(samples, SR, regions, cfg)

    xfade = 10
    assert np.array_equal(out[:300], samples[:300])
    assert np.array_equal(out[300 + xfade :], samples[600:1000])


def test_each_join_adds_exactly_one_crossfade_of_length():
    cfg = SpliceConfig(crossfade_ms=10)
    samples = ramp_signal(2000)
    regions = [Interval(0.0, 0.200), Interval(0.500, 0.700), Interval(1.000, 1.200)]
    out = render(samples, SR, regions, cfg)
    assert len(out) == 200 + 200 + 200 + 2 * 10


def test_the_crossfade_is_equal_power():
    fade_out, fade_in = _equal_power_ramps(64)
    power = fade_out**2 + fade_in**2
    assert np.allclose(power, 1.0, atol=1e-5)


def test_the_crossfade_starts_mostly_outgoing_and_ends_mostly_incoming():
    fade_out, fade_in = _equal_power_ramps(64)
    assert fade_out[0] > 0.9 and fade_in[0] < 0.2
    assert fade_out[-1] < 0.2 and fade_in[-1] > 0.9


def test_a_join_has_no_sample_sized_discontinuity():
    """A hard butt join in a sine wave clicks; a crossfaded one should not.

    Measured as the largest single-sample jump, compared against the same edit
    with the crossfade switched off.
    """
    sr = 8000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    tone = np.sin(2 * np.pi * 220 * t).astype(np.float32)
    regions = [Interval(0.0, 0.5), Interval(0.9137, 2.0)]

    faded = render(tone, sr, regions, SpliceConfig(crossfade_ms=15))
    butted = render(tone, sr, regions, SpliceConfig(crossfade_ms=0))

    worst_faded = float(np.abs(np.diff(faded)).max())
    worst_butted = float(np.abs(np.diff(butted)).max())
    assert worst_faded < worst_butted
    # And the fade leaves nothing bigger than an ordinary sample-to-sample step.
    assert worst_faded < 2.5 * float(np.abs(np.diff(tone)).max())


def test_a_crossfade_longer_than_the_removed_span_is_shrunk_to_fit():
    """Only 6ms removed but a 15ms crossfade configured: use what is available."""
    cfg = SpliceConfig(crossfade_ms=15)
    samples = ramp_signal(1000)
    regions = [Interval(0.0, 0.300), Interval(0.306, 1.000)]
    out = render(samples, SR, regions, cfg)
    assert len(out) == 300 + 694 + 3      # gap of 6 samples -> 3-sample bridge
    assert np.array_equal(out[:300], samples[:300])


def test_stereo_is_rendered_channel_wise():
    cfg = SpliceConfig(crossfade_ms=10)
    mono = ramp_signal(1000)
    stereo = np.stack([mono, mono * -1], axis=1)
    regions = [Interval(0.0, 0.300), Interval(0.600, 1.000)]
    out = render(stereo, SR, regions, cfg)
    assert out.ndim == 2 and out.shape[1] == 2
    assert np.array_equal(out[:300, 0], mono[:300])
    assert np.array_equal(out[:300, 1], (mono * -1)[:300])


def test_silence_either_side_of_a_cut_gives_a_silent_bridge():
    """Post-snap, a cut lands in silence, so the bridge contributes nothing."""
    cfg = SpliceConfig(crossfade_ms=10)
    samples = np.ones(1000, dtype=np.float32)
    samples[290:320] = 0.0   # silence around the first cut point
    samples[580:610] = 0.0   # and around the second
    regions = [Interval(0.0, 0.300), Interval(0.600, 1.000)]
    out = render(samples, SR, regions, cfg)
    bridge = out[300:310]
    assert np.allclose(bridge, 0.0)


def test_join_times_land_on_the_output_timeline():
    cfg = SpliceConfig(crossfade_ms=10)
    regions = [Interval(0.0, 0.200), Interval(0.500, 0.700), Interval(1.000, 1.200)]
    times = join_times(regions, cfg)
    assert times == pytest.approx([0.200, 0.410])


def test_join_times_of_an_unedited_file_is_empty():
    assert join_times([Interval(0, 10)], SpliceConfig()) == []


def test_the_montage_of_no_joins_is_empty():
    assert len(montage(np.ones(1000, dtype=np.float32), SR, [], context_s=1.0)) == 0


# ---------------------------------------------------------------------------
# envelope
# ---------------------------------------------------------------------------


def test_the_envelope_finds_a_quiet_window():
    sr = 8000
    samples = np.ones(sr * 2, dtype=np.float32)
    samples[sr : sr + 400] = 0.0        # 50ms of silence at 1.0s
    env = Envelope.from_samples(samples, sr, hop_ms=5, window_ms=20)
    quiet = env.quietest_between(0.9, 1.1)
    assert 1.0 <= quiet <= 1.05


def test_the_envelope_reports_a_higher_level_on_loud_audio():
    sr = 8000
    loud = Envelope.from_samples(np.ones(sr, dtype=np.float32), sr)
    quiet = Envelope.from_samples(np.full(sr, 0.01, dtype=np.float32), sr)
    assert loud.level_at(0.5) > quiet.level_at(0.5) * 10


def test_the_envelope_prefers_the_middle_when_everything_is_equally_quiet():
    env = Envelope(np.zeros(400, dtype=np.float32), hop_s=0.005)
    assert env.quietest_between(1.0, 1.2) == pytest.approx(1.1, abs=0.006)


def test_an_empty_envelope_does_not_crash():
    env = Envelope(np.zeros(0, dtype=np.float32), hop_s=0.005)
    assert env.quietest_between(1.0, 2.0) == pytest.approx(1.5)


def test_keep_regions_and_render_agree_on_length():
    """The duration the UI would show must match the samples produced."""
    cfg = SpliceConfig(crossfade_ms=10)
    samples = ramp_signal(2000)
    removals = [Interval(0.200, 0.500), Interval(1.000, 1.400)]
    regions = keep_regions(removals, duration=2.0)
    out = render(samples, SR, regions, cfg)
    from podcut.cutpoints import edited_duration

    assert len(out) / SR == pytest.approx(edited_duration(regions, cfg), abs=0.002)


# ---------------------------------------------------------------------------
# the joins montage must not add artefacts of its own
# ---------------------------------------------------------------------------


def test_the_montage_fades_each_clip_in_and_out():
    """Regression: clips were butted against the beep mid-word.

    Each clip is sliced at an arbitrary point, so without a fade the montage
    sounds like a bad edit at every clip boundary -- and the listener cannot
    tell those from the real joins they are meant to be judging.
    """
    sr = 8000
    rendered = np.ones(sr * 20, dtype=np.float32)   # constant: any dip is the fade
    clip = montage(rendered, sr, [5.0, 10.0], context_s=1.0, beep_s=0.1,
                   gap_s=0.2, clip_fade_s=0.05)

    loud = np.flatnonzero(np.abs(clip) > 0.99)
    assert len(loud) > 0
    # The first and last fully-loud samples are inside the clip, so the sample
    # immediately before the first one must be quieter: a ramp, not a step.
    first = int(loud[0])
    assert first > 0
    assert abs(float(clip[first - 1])) < 0.99


def test_the_montage_separates_the_beep_from_speech_with_silence():
    sr = 8000
    rendered = np.ones(sr * 20, dtype=np.float32)
    gap_s = 0.25
    clip = montage(rendered, sr, [5.0], context_s=1.0, beep_s=0.1,
                   gap_s=gap_s, clip_fade_s=0.02)
    # It opens with silence before the beep.
    assert np.allclose(clip[: int(sr * gap_s)], 0.0)


def test_the_montage_contains_one_clip_and_one_beep_per_join():
    sr = 8000
    rendered = np.ones(sr * 30, dtype=np.float32)
    joins = [5.0, 10.0, 15.0]
    clip = montage(rendered, sr, joins, context_s=1.0, beep_s=0.1,
                   gap_s=0.2, clip_fade_s=0.02)
    per_join = 2 * 0.2 + 0.1 + 2 * 1.0     # gap + beep + gap + clip
    expected = sr * (len(joins) * per_join + 0.2)
    assert len(clip) == pytest.approx(expected, rel=0.02)


def test_the_montage_is_stereo_safe():
    sr = 8000
    mono = np.ones(sr * 10, dtype=np.float32)
    stereo = np.stack([mono, mono], axis=1)
    clip = montage(stereo, sr, [5.0], context_s=1.0, beep_s=0.1, gap_s=0.2)
    assert clip.ndim == 2 and clip.shape[1] == 2


def test_the_montage_does_not_mutate_the_rendered_audio():
    sr = 8000
    rendered = np.ones(sr * 10, dtype=np.float32)
    before = rendered.copy()
    montage(rendered, sr, [5.0], context_s=1.0, beep_s=0.1, gap_s=0.2)
    assert np.array_equal(rendered, before)
