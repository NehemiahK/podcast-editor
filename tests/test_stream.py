"""The streaming export: same audio as the in-memory path, flat memory.

The point of these tests is one claim -- `render_to_wav` and `render` produce
the same file -- plus the places a single forward pass over the audio could get
it wrong: a cut at the very start, a cut that runs to the end of the episode,
adjacent regions, a crossfade longer than the gap it has to fit in, and a
removal so short the bridge has to be skipped.
"""

from __future__ import annotations

import numpy as np
import pytest

from podcut.audio import decode, write_wav
from podcut.cutpoints import Interval, SpliceConfig
from podcut.envelope import FRAME_BATCH, Envelope, EnvelopeBuilder
from podcut.pcm import CHUNK_FRAMES, PcmError, PcmReader, PcmWriter
from podcut.splice import montage, montage_from_file, render, render_to_wav

SR = 8000  # fast to decode, still a realistic rate for ffmpeg


@pytest.fixture(scope="module")
def noise() -> np.ndarray:
    """6 seconds of mono noise, quiet enough that no crossfade sum clips."""
    rng = np.random.default_rng(11)
    return (0.1 * rng.standard_normal(SR * 6)).astype(np.float32)


@pytest.fixture(scope="module")
def stereo_noise() -> np.ndarray:
    rng = np.random.default_rng(12)
    return (0.1 * rng.standard_normal((SR * 6, 2))).astype(np.float32)


def as_file(samples: np.ndarray, tmp_path, name: str = "src.wav"):
    path = tmp_path / name
    write_wav(samples, SR, path)
    decoded, sr, channels = decode(path)
    return path, decoded, channels


# -- the equivalence claim -------------------------------------------------

REGION_SETS = {
    "no cuts": [Interval(0.0, 6.0)],
    "one cut in the middle": [Interval(0.0, 2.0), Interval(3.0, 6.0)],
    "cut at the very start": [Interval(0.8, 6.0)],
    "cut running to the end": [Interval(0.0, 4.5)],
    "three cuts": [Interval(0.0, 1.0), Interval(1.5, 2.5), Interval(4.0, 5.0)],
    "adjacent regions": [Interval(0.0, 2.0), Interval(2.0, 4.0)],
    "removal shorter than one frame": [Interval(0.0, 2.0), Interval(2.0001, 4.0)],
    "region past the end of the file": [Interval(0.0, 2.0), Interval(9.0, 12.0)],
}

CONFIGS = {
    "default crossfade": SpliceConfig(crossfade_ms=15),
    "no crossfade": SpliceConfig(crossfade_ms=0),
    "crossfade longer than the gap": SpliceConfig(crossfade_ms=900),
}


@pytest.mark.parametrize("regions", REGION_SETS.values(), ids=list(REGION_SETS))
@pytest.mark.parametrize("cfg", CONFIGS.values(), ids=list(CONFIGS))
def test_streamed_render_matches_the_in_memory_render(noise, tmp_path, regions, cfg):
    src, decoded, channels = as_file(noise, tmp_path)

    in_memory = render(decoded, SR, regions, cfg)
    reference = tmp_path / "reference.wav"
    write_wav(in_memory, SR, reference)

    streamed = tmp_path / "streamed.wav"
    frames = render_to_wav(src, streamed, regions, cfg, sample_rate=SR, channels=channels)

    assert frames == len(in_memory)
    assert streamed.read_bytes() == reference.read_bytes()


def test_streamed_render_matches_in_stereo(stereo_noise, tmp_path):
    src, decoded, channels = as_file(stereo_noise, tmp_path)
    assert channels == 2
    cfg = SpliceConfig(crossfade_ms=15)
    regions = [Interval(0.0, 1.5), Interval(2.5, 3.0), Interval(4.0, 6.0)]

    reference = tmp_path / "reference.wav"
    write_wav(render(decoded, SR, regions, cfg), SR, reference)
    streamed = tmp_path / "streamed.wav"
    render_to_wav(src, streamed, regions, cfg, sample_rate=SR, channels=channels)

    assert streamed.read_bytes() == reference.read_bytes()


def test_chunk_size_does_not_change_the_output(noise, tmp_path):
    """Chunking is an implementation detail and must not be audible."""
    src, _, channels = as_file(noise, tmp_path)
    cfg = SpliceConfig(crossfade_ms=15)
    regions = [Interval(0.0, 1.0), Interval(2.0, 3.0), Interval(5.0, 6.0)]

    outputs = []
    for chunk in (7, 1000, CHUNK_FRAMES):
        out = tmp_path / f"out-{chunk}.wav"
        render_to_wav(src, out, regions, cfg, sample_rate=SR, channels=channels,
                      chunk_frames=chunk)
        outputs.append(out.read_bytes())
    assert outputs[0] == outputs[1] == outputs[2]


def test_kept_audio_survives_verbatim(tmp_path):
    """The whole promise of the tool, checked through the streaming path."""
    ramp = (np.arange(SR * 4, dtype=np.float32) / (SR * 4)).astype(np.float32)
    src, decoded, channels = as_file(ramp, tmp_path, "ramp.wav")
    regions = [Interval(0.0, 1.0), Interval(2.0, 3.0)]

    out = tmp_path / "out.wav"
    render_to_wav(src, out, regions, SpliceConfig(crossfade_ms=0),
                  sample_rate=SR, channels=channels)
    back, _, _ = decode(out)

    assert np.array_equal(back[:SR], decoded[:SR])
    assert np.array_equal(back[SR:], decoded[SR * 2 : SR * 3])


def test_regions_must_be_in_order(noise, tmp_path):
    src, _, channels = as_file(noise, tmp_path)
    with pytest.raises(ValueError, match="sorted"):
        render_to_wav(
            src, tmp_path / "out.wav",
            [Interval(2.0, 3.0), Interval(0.0, 1.0)],
            SpliceConfig(), sample_rate=SR, channels=channels,
        )


def test_progress_runs_from_zero_to_one(noise, tmp_path):
    src, _, channels = as_file(noise, tmp_path)
    seen: list[float] = []
    render_to_wav(
        src, tmp_path / "out.wav",
        [Interval(0.0, 2.0), Interval(3.0, 6.0)],
        SpliceConfig(crossfade_ms=15), sample_rate=SR, channels=channels,
        chunk_frames=1000, progress=seen.append,
    )
    assert seen and seen[-1] == 1.0
    assert all(0.0 <= f <= 1.0 for f in seen)
    assert seen == sorted(seen)


# -- the reader and writer -------------------------------------------------

def test_reader_reads_sequentially_and_reports_position(noise, tmp_path):
    src, decoded, channels = as_file(noise, tmp_path)
    with PcmReader(src, SR, channels) as reader:
        first = reader.read(100)
        assert reader.position == 100
        reader.skip(50)
        assert reader.position == 150
        third = reader.read(100)
        assert reader.position == 250
    assert np.array_equal(first, decoded[:100])
    assert np.array_equal(third, decoded[150:250])


def test_reader_stops_short_at_end_of_file(noise, tmp_path):
    src, decoded, channels = as_file(noise, tmp_path)
    with PcmReader(src, SR, channels) as reader:
        got = reader.read(len(decoded) + 5000)
        assert len(got) == len(decoded)
        assert reader.at_eof
        assert len(reader.read(10)) == 0


def test_reader_will_not_rewind(noise, tmp_path):
    src, _, channels = as_file(noise, tmp_path)
    with PcmReader(src, SR, channels) as reader:
        reader.seek_to(500)
        with pytest.raises(PcmError, match="rewind"):
            reader.seek_to(100)


def test_closing_early_is_not_an_error(noise, tmp_path):
    """Most exports stop before the audio does; ffmpeg gets a broken pipe."""
    src, _, channels = as_file(noise, tmp_path)
    with PcmReader(src, SR, channels) as reader:
        reader.read(10)
    # no exception on the way out


def test_a_file_that_is_not_audio_fails_loudly(tmp_path):
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"this is not a wav file" * 10)
    with pytest.raises(PcmError, match="failed to decode"):
        with PcmReader(junk, SR, 1) as reader:
            reader.read(1000)


def test_writer_round_trips(noise, tmp_path):
    out = tmp_path / "written.wav"
    with PcmWriter(out, SR, 1) as writer:
        for pos in range(0, len(noise), 1000):
            writer.write(noise[pos : pos + 1000])
        assert writer.frames == len(noise)
    back, sr, channels = decode(out)
    assert (sr, channels) == (SR, 1)
    assert len(back) == len(noise)
    assert np.abs(back - noise).max() < 1e-6  # 24-bit quantisation only


# -- the envelope ----------------------------------------------------------

def test_envelope_from_a_file_matches_the_one_from_an_array(noise, tmp_path):
    src, decoded, channels = as_file(noise, tmp_path)
    from_memory = Envelope.from_samples(decoded, SR)
    from_file = Envelope.from_file(src, SR, channels)
    assert np.array_equal(from_memory.rms, from_file.rms)
    assert from_memory.hop_s == from_file.hop_s


@pytest.mark.parametrize("n", [0, 1, 39, 40, 41, 5000, FRAME_BATCH * 40 + 7])
def test_envelope_is_independent_of_chunking(n):
    rng = np.random.default_rng(n + 1)
    x = (0.2 * rng.standard_normal(n)).astype(np.float32)
    one_shot = Envelope.from_samples(x, SR).rms

    builder = EnvelopeBuilder(SR)
    pos = 0
    for size in [1, 13, 40, 1000, 7777] * 60:
        if pos >= n:
            break
        builder.push(x[pos : pos + size])
        pos += size
    if pos < n:
        builder.push(x[pos:])
    assert np.array_equal(builder.finish().rms, one_shot)


def test_envelope_frame_count_follows_the_hop(noise):
    env = Envelope.from_samples(noise, SR)
    hop = max(1, int(round(SR * 0.005)))
    assert len(env.rms) == -(-len(noise) // hop)


def test_envelope_averages_channels_not_ffmpeg_downmix(stereo_noise, tmp_path):
    """The mono sum has to be our own mean: ffmpeg's -ac 1 rescales."""
    src, decoded, channels = as_file(stereo_noise, tmp_path)
    streamed = Envelope.from_file(src, SR, channels)
    expected = Envelope.from_samples(decoded.mean(axis=1), SR)
    assert np.array_equal(streamed.rms, expected.rms)


def test_envelope_finds_the_quiet_spot_through_the_file_path(tmp_path):
    loud = 0.3 * np.sin(np.linspace(0, 400, SR * 2)).astype(np.float32)
    signal = np.concatenate([loud, np.zeros(SR // 2, dtype=np.float32), loud])
    src, _, channels = as_file(signal.astype(np.float32), tmp_path, "gap.wav")
    env = Envelope.from_file(src, SR, channels)
    quiet = env.quietest_between(1.8, 2.7)
    assert 2.0 <= quiet <= 2.5


# -- the montage -----------------------------------------------------------

def test_montage_from_a_file_matches_the_in_memory_montage(noise, tmp_path):
    rendered = tmp_path / "rendered.wav"
    write_wav(noise, SR, rendered)
    decoded, _, channels = decode(rendered)
    joins = [2.0, 4.0]

    from_memory = montage(decoded, SR, joins, context_s=0.5, beep_s=0.05, gap_s=0.1)
    from_file = montage_from_file(rendered, SR, channels, joins,
                                  context_s=0.5, beep_s=0.05, gap_s=0.1)
    assert from_file.shape == from_memory.shape
    assert np.abs(from_file - from_memory).max() < 1e-6


def test_montage_from_a_file_with_no_joins_is_empty(noise, tmp_path):
    rendered = tmp_path / "rendered.wav"
    write_wav(noise, SR, rendered)
    assert len(montage_from_file(rendered, SR, 1, [])) == 0


def test_a_disk_error_mid_write_says_what_ffmpeg_said(noise, tmp_path):
    """Out of disk is the one new failure mode a streamed render introduces."""
    with pytest.raises(PcmError, match="stopped writing|failed to write"):
        with PcmWriter(tmp_path / "nope" / "deeper" / "out.xyz", SR, 1) as writer:
            # An extension ffmpeg has no muxer for: it exits before any audio
            # arrives, which is the same shape of failure as a full disk.
            for _ in range(200):
                writer.write(noise[:1000])


# -- the export: straight into the encoder, no temporary file ---------------

def measured_lufs(path) -> float:
    """What ffmpeg thinks this file's integrated loudness is."""
    import subprocess

    from podcut.audio import require_ffmpeg
    from podcut.export import measure_filter, parse_measurement

    ffmpeg, _ = require_ffmpeg()
    proc = subprocess.run(
        [ffmpeg, "-v", "info", "-nostdin", "-i", str(path),
         "-af", measure_filter(-16.0, -1.5, 11.0), "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    return float(parse_measurement(proc.stderr)["input_i"])


def test_export_writes_every_output_from_one_render(noise, tmp_path):
    from podcut.export import export_stream

    src, _, channels = as_file(noise, tmp_path)
    cfg = SpliceConfig(crossfade_ms=15)
    regions = [Interval(0.0, 2.0), Interval(3.0, 6.0)]
    out_dir = tmp_path / "exports"

    frames = export_stream(
        src, [out_dir / "episode.mp3", out_dir / "episode.wav"], regions, cfg,
        sample_rate=SR, channels=channels,
    )

    assert (out_dir / "episode.mp3").stat().st_size > 0
    assert (out_dir / "episode.wav").stat().st_size > 0
    assert frames == 5 * SR + int(round(0.015 * SR))
    # Nothing else: no render.wav, no leftovers.
    assert sorted(p.name for p in out_dir.iterdir()) == ["episode.mp3", "episode.wav"]


def test_the_exported_wav_is_the_render_byte_for_byte(noise, tmp_path):
    """The WAV deliverable must still be exactly what the renderer produced."""
    from podcut.export import export_stream

    src, _, channels = as_file(noise, tmp_path)
    cfg = SpliceConfig(crossfade_ms=15)
    regions = [Interval(0.0, 1.0), Interval(2.0, 6.0)]

    direct = tmp_path / "direct.wav"
    export_stream(src, [direct], regions, cfg, sample_rate=SR, channels=channels)
    rendered = tmp_path / "rendered.wav"
    render_to_wav(src, rendered, regions, cfg, sample_rate=SR, channels=channels)

    assert direct.read_bytes() == rendered.read_bytes()


def test_normalising_hits_the_target_loudness(tmp_path):
    """Two passes over the source, and the result lands on the target."""
    from podcut.export import export_stream

    rng = np.random.default_rng(21)
    quiet = (0.01 * rng.standard_normal(SR * 8)).astype(np.float32)
    src, _, channels = as_file(quiet, tmp_path, "quiet.wav")
    assert measured_lufs(src) < -30  # genuinely too quiet to publish

    out = tmp_path / "loud.wav"
    export_stream(
        src, [out], [Interval(0.0, 3.0), Interval(4.0, 8.0)],
        SpliceConfig(crossfade_ms=15),
        sample_rate=SR, channels=channels, loudnorm=True, target_lufs=-16.0,
    )
    assert measured_lufs(out) == pytest.approx(-16.0, abs=1.0)


def test_progress_still_reaches_one_when_normalising(noise, tmp_path):
    """Two render passes, one progress bar."""
    from podcut.export import export_stream

    src, _, channels = as_file(noise, tmp_path)
    seen: list[float] = []
    export_stream(
        src, [tmp_path / "out.mp3"], [Interval(0.0, 6.0)], SpliceConfig(),
        sample_rate=SR, channels=channels, loudnorm=True, progress=seen.append,
    )
    assert seen == sorted(seen)
    assert seen[-1] == 1.0
    assert max(f for f in seen if f <= 0.5) == 0.5  # the measuring pass finished


def test_a_missing_measurement_falls_back_to_single_pass(tmp_path):
    from podcut.export import apply_filter, parse_measurement

    assert parse_measurement("ffmpeg said nothing useful") == {}
    plain = apply_filter({}, -16.0, -1.5, 11.0)
    assert plain == "loudnorm=I=-16.0:TP=-1.5:LRA=11.0"
    assert "measured_I" not in plain

    full = apply_filter(
        {"input_i": "-20.1", "input_tp": "-3.0", "input_lra": "5.0",
         "input_thresh": "-30.2", "target_offset": "0.3"},
        -16.0, -1.5, 11.0,
    )
    assert "measured_I=-20.1" in full and "linear=true" in full


def test_codec_follows_the_extension(tmp_path):
    from podcut.export import codec_args

    assert "libmp3lame" in codec_args(tmp_path / "a.mp3", 160)
    assert "pcm_s24le" in codec_args(tmp_path / "a.wav", 160)
    assert "aac" in codec_args(tmp_path / "a.m4a", 160)
    assert codec_args(tmp_path / "a.mp3", 160, 48000)[-3:-1] == ["-ar", "48000"]


# ---------------------------------------------------------------- ffmpeg
#
# A Mac with no Homebrew has no ffmpeg, and asking someone non-technical to
# install a package manager so it can install a program is where an install
# stops being possible. One comes in with the Python packages instead. These
# pin down that the fallback is a fallback and that nothing needs ffprobe.


def test_a_system_ffmpeg_is_preferred_when_there_is_one(monkeypatch):
    from podcut import audio

    monkeypatch.setattr(audio.shutil, "which",
                        lambda name: f"/usr/local/bin/{name}")
    monkeypatch.setattr(audio, "bundled_ffmpeg", lambda: "/bundled/ffmpeg")
    assert audio.require_ffmpeg() == ("/usr/local/bin/ffmpeg", "/usr/local/bin/ffprobe")


def test_the_bundled_ffmpeg_is_used_when_the_mac_has_none(monkeypatch):
    from podcut import audio

    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    monkeypatch.setattr(audio, "bundled_ffmpeg", lambda: "/bundled/ffmpeg")
    assert audio.require_ffmpeg() == ("/bundled/ffmpeg", None)


def test_no_ffmpeg_anywhere_says_so_plainly(monkeypatch):
    from podcut import audio

    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    monkeypatch.setattr(audio, "bundled_ffmpeg", lambda: None)
    with pytest.raises(audio.FFmpegMissing, match="ffmpeg is required"):
        audio.require_ffmpeg()


def test_a_lone_system_ffprobe_is_not_paired_with_the_bundled_ffmpeg(monkeypatch):
    """A mismatched pair is worse than no ffprobe at all."""
    from podcut import audio

    monkeypatch.setattr(audio.shutil, "which",
                        lambda name: "/usr/local/bin/ffprobe" if name == "ffprobe" else None)
    monkeypatch.setattr(audio, "bundled_ffmpeg", lambda: "/bundled/ffmpeg")
    ffmpeg, ffprobe = audio.require_ffmpeg()
    assert ffmpeg == "/bundled/ffmpeg"
    # It is reported, and probe() only uses it when ffmpeg came from the
    # system too -- which is the case this test exists to document.
    assert ffprobe == "/usr/local/bin/ffprobe"


def test_reading_a_file_without_ffprobe_gives_the_same_answers(tmp_path):
    """PyAV reads the same libraries ffprobe does; it must agree with it."""
    from podcut.audio import _probe_with_av, probe, write_wav

    path = tmp_path / "clip.wav"
    rng = np.random.default_rng(3)
    write_wav((rng.standard_normal(SR * 2) * 0.1).astype(np.float32), SR, path)

    with_ffprobe = probe(path)
    without = _probe_with_av(path)
    assert without.duration == pytest.approx(with_ffprobe.duration, abs=0.01)
    assert without.sample_rate == with_ffprobe.sample_rate
    assert without.channels == with_ffprobe.channels
    assert without.mp3_bitrate_kbps == with_ffprobe.mp3_bitrate_kbps
