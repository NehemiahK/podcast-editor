"""Transcript + EDL -> rendered samples, end to end, with no ffmpeg.

Each synthetic "word" is a run of samples whose value is that word's id, and
the silence between words is 0. So after rendering, the set of values present
in the output tells us exactly which words survived -- which is how the PRD's
acceptance criteria 4 and 5 get tested without a real episode.
"""

from __future__ import annotations

import numpy as np
import pytest

from podcut.cutpoints import SpliceConfig, edited_duration, plan_removals
from podcut.edl import EDL, Cut
from podcut.envelope import Envelope
from podcut.project import Project
from podcut.splice import render

from .conftest import build_transcript

SR = 1000          # 1 sample per ms
WORD_MS = 400
GAP_MS = 200       # wide enough that padding never has to scale down


def synth(n_words: int = 12):
    """Returns (samples, transcript). Word k occupies samples valued k."""
    pieces = [np.zeros(GAP_MS, dtype=np.float32)]
    spec = []
    t = GAP_MS / SR
    for i in range(n_words):
        pieces.append(np.full(WORD_MS, float(i + 1), dtype=np.float32))
        spec.append((f"w{i + 1}", t, t + WORD_MS / SR))
        t += WORD_MS / SR
        pieces.append(np.zeros(GAP_MS, dtype=np.float32))
        t += GAP_MS / SR
    samples = np.concatenate(pieces)
    transcript = build_transcript(spec, duration=len(samples) / SR)
    return samples, transcript


def words_present(rendered: np.ndarray) -> set[int]:
    """Which word ids still have a meaningful amount of audio in the output."""
    values, counts = np.unique(np.rint(rendered).astype(int), return_counts=True)
    # Ignore silence, and ignore stray samples left by a crossfade ramp.
    return {int(v) for v, c in zip(values, counts) if v != 0 and c > WORD_MS * 0.5}


CFG = SpliceConfig(crossfade_ms=10, trim_silence=False, trim_edges=False)


def test_an_empty_edl_reproduces_the_audio_exactly():
    samples, transcript = synth()
    _, regions, _ = plan_removals([], transcript, CFG)
    out = render(samples, SR, regions, CFG)
    assert np.array_equal(out, samples)


def test_cut_words_disappear_and_the_rest_survive():
    samples, transcript = synth()
    cuts = [Cut.new(4, 4, "ai", "filler", "um"), Cut.new(9, 10, "ai", "retake", "")]
    _, regions, skipped = plan_removals(cuts, transcript, CFG)
    out = render(samples, SR, regions, CFG)

    assert skipped == []
    assert words_present(out) == {1, 2, 3, 5, 6, 7, 8, 11, 12}


def test_a_disabled_cut_keeps_its_words():
    samples, transcript = synth()
    enabled = Cut.new(4, 4, "ai", "filler", "um")
    disabled = Cut.new(9, 9, "ai", "filler", "uh", enabled=False)
    _, regions, _ = plan_removals([enabled, disabled], transcript, CFG)
    out = render(samples, SR, regions, CFG)
    assert 4 not in words_present(out)
    assert 9 in words_present(out)


def test_restoring_a_cut_and_re_rendering_gives_the_audio_back():
    """PRD acceptance criterion: restoring any cut re-exports correct audio."""
    samples, transcript = synth()
    edl = EDL(cuts=[Cut.new(4, 4, "ai", "filler", "um"), Cut.new(9, 9, "ai", "filler", "uh")])

    _, regions, _ = plan_removals(edl.cuts, transcript, CFG)
    before = render(samples, SR, regions, CFG)
    assert words_present(before) == {1, 2, 3, 5, 6, 7, 8, 10, 11, 12}

    edl.set_enabled(edl.cuts[1].id, False)
    _, regions2, _ = plan_removals(edl.cuts, transcript, CFG)
    after = render(samples, SR, regions2, CFG)

    assert words_present(after) == {1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12}
    assert len(after) > len(before)

    # And re-enabling it returns to exactly the first render.
    edl.set_enabled(edl.cuts[1].id, True)
    _, regions3, _ = plan_removals(edl.cuts, transcript, CFG)
    again = render(samples, SR, regions3, CFG)
    assert np.array_equal(again, before)


def test_rendering_never_mutates_the_source_array():
    """The in-memory stand-in for 'the original audio is never modified'."""
    samples, transcript = synth()
    original = samples.copy()
    cuts = [Cut.new(3, 5, "ai", "instruction", "the weather")]
    _, regions, _ = plan_removals(cuts, transcript, CFG)
    render(samples, SR, regions, CFG)
    assert np.array_equal(samples, original)


def test_repeated_renders_are_identical():
    samples, transcript = synth()
    cuts = [Cut.new(4, 4, "ai", "filler", "um")]
    _, regions, _ = plan_removals(cuts, transcript, CFG)
    first = render(samples, SR, regions, CFG)
    second = render(samples, SR, regions, CFG)
    assert np.array_equal(first, second)


def test_the_reported_duration_matches_the_rendered_samples():
    """What the UI would show must equal what the file actually is."""
    samples, transcript = synth()
    cuts = [Cut.new(2, 2, "ai", "filler", ""), Cut.new(7, 8, "ai", "retake", "")]
    _, regions, _ = plan_removals(cuts, transcript, CFG)
    out = render(samples, SR, regions, CFG)
    assert len(out) / SR == pytest.approx(edited_duration(regions, CFG), abs=0.002)


def test_snapping_against_a_real_envelope_keeps_cuts_in_the_silence():
    """With silence between words, every cut point should land in it."""
    samples, transcript = synth()
    envelope = Envelope.from_samples(samples, SR, hop_ms=5, window_ms=20)
    cuts = [Cut.new(4, 4, "ai", "filler", "um")]
    removals, regions, _ = plan_removals(cuts, transcript, CFG, envelope)

    out = render(samples, SR, regions, CFG)
    assert words_present(out) == {1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12}
    # Both cut points sit in a zero-valued stretch of the source.
    for iv in removals:
        assert abs(float(samples[int(iv.start * SR)])) < 0.5
        assert abs(float(samples[int(iv.end * SR)])) < 0.5


def test_silence_trimming_shortens_a_long_pause_without_losing_words():
    samples, transcript = synth()
    # Stretch the gap after word 6 into a 3s pause.
    insert_at = int((transcript.word(6).end + 0.05) * SR)
    stretched = np.concatenate(
        [samples[:insert_at], np.zeros(3 * SR, dtype=np.float32), samples[insert_at:]]
    )
    spec = [
        (w.text, w.start, w.end) if w.id <= 6 else (w.text, w.start + 3.0, w.end + 3.0)
        for w in transcript.words
    ]
    stretched_transcript = build_transcript(spec, duration=len(stretched) / SR)

    cfg = SpliceConfig(crossfade_ms=10, max_pause_s=1.2, target_pause_s=0.7, trim_edges=False)
    removals, regions, _ = plan_removals([], stretched_transcript, cfg)
    out = render(stretched, SR, regions, cfg)

    assert len(removals) == 1
    assert words_present(out) == set(range(1, 13))        # nothing lost
    assert len(out) < len(stretched)                      # but it is shorter


# ---------------------------------------------------------------------------
# the original file
# ---------------------------------------------------------------------------


def test_a_project_hashes_the_original_and_makes_it_read_only(tmp_path):
    source = tmp_path / "episode.mp3"
    source.write_bytes(b"not really audio, but bytes are bytes")

    project = Project.create(source, tmp_path / "ep.podcut")
    ok, digest = project.verify_original()
    assert ok
    assert project.meta["original_sha256"] == digest
    # Read-only on disk, so a stray write fails loudly instead of silently.
    import os
    import stat

    mode = stat.S_IMODE(os.stat(project.original_path).st_mode)
    assert not mode & stat.S_IWUSR


def test_verify_notices_a_changed_original(tmp_path):
    source = tmp_path / "episode.mp3"
    source.write_bytes(b"original bytes")
    project = Project.create(source, tmp_path / "ep.podcut")

    import os
    import stat

    os.chmod(project.original_path, stat.S_IRUSR | stat.S_IWUSR)
    project.original_path.write_bytes(b"tampered")

    ok, digest = project.verify_original()
    assert not ok
    assert digest != project.meta["original_sha256"]


def test_the_source_file_is_untouched_by_creating_a_project(tmp_path):
    source = tmp_path / "episode.mp3"
    payload = b"the user's actual file"
    source.write_bytes(payload)
    Project.create(source, tmp_path / "ep.podcut")
    assert source.read_bytes() == payload


# ---------------------------------------------------------------------------
# transcription device selection
# ---------------------------------------------------------------------------


def test_mps_forces_float32_because_metal_supports_nothing_else():
    """CTranslate2's Metal backend only does float32.

    Sending int8 there fails at model load with an error that does not mention
    the compute type, so the pairing is corrected up front and reported.
    """
    from podcut.transcribe import resolve_device

    device, compute, note = resolve_device("mps", "int8")
    assert (device, compute) == ("mps", "float32")
    assert "mps" in note and "int8" in note


def test_a_valid_device_pairing_is_left_alone():
    from podcut.transcribe import resolve_device

    assert resolve_device("cpu", "int8") == ("cpu", "int8", None)
    assert resolve_device("cuda", "float16") == ("cuda", "float16", None)
    assert resolve_device("mps", "float32") == ("mps", "float32", None)
