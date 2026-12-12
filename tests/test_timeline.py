"""The finished episode as a sequence of clips, once audio can be added to it.

The property that matters most here is the dull one: an episode nobody has
added anything to must render exactly as it did before. Everything else is
new behaviour; that one is a promise to edits somebody already approved.
"""

from __future__ import annotations

import numpy as np
import pytest

from podcut import timeline as tl
from podcut.cutpoints import Interval, SpliceConfig, plan_removals
from podcut.edl import EDL, Cut, Insert
from podcut.splice import render_stream, render_timeline

from .conftest import build_transcript, evenly_spaced

SR = 16000


class Collect:
    """A sink that keeps what it was given, so two renders can be compared."""

    def __init__(self):
        self.parts = []

    def write(self, samples):
        self.parts.append(np.asarray(samples).copy())

    def out(self):
        return np.concatenate(self.parts) if self.parts else np.zeros(0, np.float32)


@pytest.fixture
def episode(tmp_path):
    from podcut.audio import write_wav

    tone = (np.sin(2 * np.pi * 220 * np.arange(SR * 12) / SR) * 0.3).astype(np.float32)
    path = tmp_path / "ep.wav"
    write_wav(tone, SR, path)
    return path


@pytest.fixture
def jingle(tmp_path):
    from podcut.audio import write_wav

    tone = (np.sin(2 * np.pi * 880 * np.arange(SR * 3) / SR) * 0.3).astype(np.float32)
    path = tmp_path / "ad.wav"
    write_wav(tone, SR, path)
    return path


def test_an_episode_with_nothing_added_renders_exactly_as_before(episode):
    """The whole feature is allowed to exist only if this holds."""
    regions = [Interval(0.0, 2.0), Interval(3.0, 5.5), Interval(7.0, 11.0)]
    cfg = SpliceConfig()

    before = Collect()
    render_stream(episode, before, regions, cfg, sample_rate=SR, channels=1)

    clips = [tl.Clip(tl.EPISODE, episode, r.start, r.end) for r in regions]
    after = Collect()
    render_timeline(clips, after, cfg, sample_rate=SR, channels=1)

    x, y = before.out(), after.out()
    assert x.shape == y.shape
    assert np.array_equal(x, y), "the no-insert path must be sample for sample"


def test_added_audio_lands_between_the_words_it_was_anchored_to(episode, jingle):
    tr = build_transcript(evenly_spaced(10), duration=12.0)
    word = tr.words[5]
    edl = EDL(cuts=[], inserts=[
        Insert.new(jingle.name, "Ad break", word.id, duration=3.0),
    ])
    clips, _ = tl.build(tr, edl, SpliceConfig(), episode_path=episode,
                        media_dir=jingle.parent)

    # Exactly one insert, somewhere in the middle. The episode either side
    # of it is in several clips already, because tightening the long pauses
    # splits it -- that is the ordinary state of an edited episode.
    i = [n for n, c in enumerate(clips) if c.kind == tl.INSERT]
    assert len(i) == 1
    at = i[0]
    assert 0 < at < len(clips) - 1
    # It begins where that word begins, in the ORIGINAL episode: the clip
    # before it stops there and the clip after it picks up from there.
    assert clips[at - 1].end == pytest.approx(word.start)
    assert clips[at + 1].start == pytest.approx(word.start)
    # And the episode is longer by exactly what was added. Measured against
    # the same episode with nothing added, not against the transcript's
    # duration: trimming pauses and edge silence already shortens it.
    plain, _ = tl.build(tr, EDL(cuts=[], inserts=[]), SpliceConfig(),
                        episode_path=episode, media_dir=jingle.parent)
    assert tl.total_length(clips) == pytest.approx(tl.total_length(plain) + 3.0)


def test_the_anchor_is_a_word_so_cutting_before_it_does_not_move_it(episode, jingle):
    """An ad pinned to a time would slide the moment anything before it went."""
    tr = build_transcript(evenly_spaced(12), duration=12.0)
    anchor = tr.words[8]
    ins = Insert.new(jingle.name, "Ad", anchor.id, duration=3.0)

    plain, _ = tl.build(tr, EDL(cuts=[], inserts=[ins]), SpliceConfig(),
                        episode_path=episode, media_dir=jingle.parent)
    cut = Cut.new(tr.words[1].id, tr.words[2].id, "user", "other")
    after, _ = tl.build(tr, EDL(cuts=[cut], inserts=[ins]), SpliceConfig(),
                        episode_path=episode, media_dir=jingle.parent)

    def ad_follows(clips):
        i = next(i for i, c in enumerate(clips) if c.kind == tl.INSERT)
        return clips[i + 1].start if i + 1 < len(clips) else None

    # It still sits in front of the same moment of the recording...
    assert ad_follows(plain) == pytest.approx(ad_follows(after))
    # ...even though it is now heard earlier, because of the cut before it.
    ad_at = lambda cs: next(c.at for c in cs if c.kind == tl.INSERT)
    assert ad_at(after) < ad_at(plain)


def test_an_outro_goes_after_the_last_word(episode, jingle):
    tr = build_transcript(evenly_spaced(8), duration=12.0)
    edl = EDL(cuts=[], inserts=[Insert.new(jingle.name, "Outro", -1, duration=3.0)])
    clips, _ = tl.build(tr, edl, SpliceConfig(), episode_path=episode,
                        media_dir=jingle.parent)
    assert clips[-1].kind == tl.INSERT
    assert clips[-1].label == "Outro"


def test_an_insert_switched_off_is_not_in_the_episode(episode, jingle):
    tr = build_transcript(evenly_spaced(8), duration=12.0)
    off = Insert.new(jingle.name, "Ad", tr.words[4].id, duration=3.0, enabled=False)
    clips, _ = tl.build(tr, EDL(cuts=[], inserts=[off]), SpliceConfig(),
                        episode_path=episode, media_dir=jingle.parent)
    plain, _ = tl.build(tr, EDL(cuts=[], inserts=[]), SpliceConfig(),
                        episode_path=episode, media_dir=jingle.parent)
    assert all(c.kind == tl.EPISODE for c in clips)
    assert tl.total_length(clips) == pytest.approx(tl.total_length(plain))


def test_trimming_added_audio_shortens_what_is_heard(episode, jingle):
    tr = build_transcript(evenly_spaced(8), duration=12.0)
    ins = Insert.new(jingle.name, "Ad", tr.words[4].id, duration=3.0,
                     start_at=0.5, end_at=2.0)
    clips, _ = tl.build(tr, EDL(cuts=[], inserts=[ins]), SpliceConfig(),
                        episode_path=episode, media_dir=jingle.parent)
    ad = next(c for c in clips if c.kind == tl.INSERT)
    assert ad.start == pytest.approx(0.5)
    assert ad.end == pytest.approx(2.0)
    plain, _ = tl.build(tr, EDL(cuts=[], inserts=[]), SpliceConfig(),
                        episode_path=episode, media_dir=jingle.parent)
    assert tl.total_length(clips) == pytest.approx(tl.total_length(plain) + 1.5)


def test_two_inserts_on_the_same_word_keep_the_order_they_were_added(episode, jingle):
    tr = build_transcript(evenly_spaced(8), duration=12.0)
    word = tr.words[4].id
    first = Insert.new(jingle.name, "First", word, duration=3.0)
    second = Insert.new(jingle.name, "Second", word, duration=3.0)
    clips, _ = tl.build(tr, EDL(cuts=[], inserts=[first, second]), SpliceConfig(),
                        episode_path=episode, media_dir=jingle.parent)
    labels = [c.label for c in clips if c.kind == tl.INSERT]
    assert labels == ["First", "Second"]


def test_the_rendered_episode_really_contains_the_added_audio(episode, jingle):
    """Not just the arithmetic: the ad's own tone has to be in the output."""
    clips = [
        tl.Clip(tl.EPISODE, episode, 0.0, 3.0),
        tl.Clip(tl.INSERT, jingle, 0.0, 2.0, label="Ad"),
        tl.Clip(tl.EPISODE, episode, 3.0, 6.0),
    ]
    sink = Collect()
    render_timeline(clips, sink, SpliceConfig(), sample_rate=SR, channels=1)
    out = sink.out()
    assert len(out) == pytest.approx(SR * 8, rel=0.01)

    def tone_at(t):
        seg = out[int(t * SR): int(t * SR) + 2048]
        freqs = np.fft.rfftfreq(len(seg), 1 / SR)
        return freqs[np.argmax(np.abs(np.fft.rfft(seg)))]

    assert tone_at(1.0) == pytest.approx(220, abs=12)   # the episode
    assert tone_at(4.0) == pytest.approx(880, abs=12)   # the ad
    assert tone_at(6.5) == pytest.approx(220, abs=12)   # back to the episode


def test_the_join_into_added_audio_does_not_click(episode, jingle):
    """A hard cut between two recordings is a click; it gets a short fade."""
    clips = [
        tl.Clip(tl.EPISODE, episode, 0.0, 3.0),
        tl.Clip(tl.INSERT, jingle, 0.0, 2.0),
    ]
    sink = Collect()
    render_timeline(clips, sink, SpliceConfig(), sample_rate=SR, channels=1)
    out = sink.out()
    seam = int(3.0 * SR)
    # Either side of the seam the signal is quiet, because both edges faded.
    assert abs(float(out[seam - 1])) < 0.05
    assert abs(float(out[seam + 1])) < 0.05
    # And nowhere in the output is there a jump bigger than the signal's own.
    assert float(np.max(np.abs(np.diff(out)))) < 0.2


def test_runs_group_only_neighbours_from_the_same_file(episode, jingle):
    clips = [
        tl.Clip(tl.EPISODE, episode, 0.0, 1.0),
        tl.Clip(tl.EPISODE, episode, 2.0, 3.0),
        tl.Clip(tl.INSERT, jingle, 0.0, 1.0),
        tl.Clip(tl.EPISODE, episode, 3.0, 4.0),
    ]
    assert [len(r) for r in tl.runs(clips)] == [2, 1, 1]
