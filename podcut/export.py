"""Encoding the rendered audio to a deliverable file.

`export_stream` is the real path: it renders the edit straight into ffmpeg, so
nothing is held in memory and nothing lands on disk but the deliverable itself.
`export` (from an array) and `encode` (from a WAV already written) remain for
the montage and the self-test, which both have the audio in hand already.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from .audio import require_ffmpeg, write_wav


def measure_filter(target_i: float, target_tp: float, target_lra: float) -> str:
    """The filter for loudnorm's first pass, which only measures."""
    return f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json"


def parse_measurement(ffmpeg_output: str) -> dict:
    """Pull loudnorm's JSON block out of whatever ffmpeg printed."""
    match = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", ffmpeg_output, re.S)
    if not match:
        return {}
    try:
        return json.loads(match[-1])
    except json.JSONDecodeError:
        return {}


def apply_filter(
    measured: dict, target_i: float, target_tp: float, target_lra: float
) -> str:
    """The filter for loudnorm's second pass, which does the work.

    Two passes beat one for a spoken-word mix: the single-pass filter adapts as
    it goes, so a quiet opening comes out louder than the same speech later.
    With the whole episode measured first it can apply one linear gain.
    """
    if not measured:
        return f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
    return (
        f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
        f":measured_I={measured['input_i']}"
        f":measured_TP={measured['input_tp']}"
        f":measured_LRA={measured['input_lra']}"
        f":measured_thresh={measured['input_thresh']}"
        f":offset={measured.get('target_offset', 0)}"
        ":linear=true:print_format=summary"
    )


def _loudnorm_measure(wav: Path, target_i: float, target_tp: float, target_lra: float) -> dict:
    """Measure a WAV already on disk (the `encode` path)."""
    ffmpeg, _ = require_ffmpeg()
    proc = subprocess.run(
        [
            ffmpeg, "-v", "info", "-nostdin", "-i", str(wav),
            "-af", measure_filter(target_i, target_tp, target_lra),
            "-f", "null", "-",
        ],
        capture_output=True, text=True, check=True,
    )
    return parse_measurement(proc.stderr)


def codec_args(
    out_path: Path, mp3_bitrate_kbps: int, sample_rate: int | None = None
) -> list[str]:
    """ffmpeg's output arguments for one deliverable, chosen by extension."""
    args: list[str] = []
    suffix = out_path.suffix.lower()
    if suffix == ".mp3":
        args += ["-codec:a", "libmp3lame", "-b:a", f"{mp3_bitrate_kbps}k"]
    elif suffix == ".wav":
        args += ["-codec:a", "pcm_s24le"]
    elif suffix in (".m4a", ".aac"):
        args += ["-codec:a", "aac", "-b:a", f"{mp3_bitrate_kbps}k"]
    if sample_rate:
        args += ["-ar", str(sample_rate)]
    return args + [str(out_path)]


def encode(
    wav_path: str | Path,
    out_path: str | Path,
    *,
    mp3_bitrate_kbps: int = 160,
    loudnorm: bool = False,
    target_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
    sample_rate: int | None = None,
) -> Path:
    """Encode an already-rendered WAV to the deliverable, optionally normalised.

    Separate from `export` so a streaming render can hand over a file it wrote
    a chunk at a time, instead of an array it had to hold whole.
    """
    ffmpeg, _ = require_ffmpeg()
    wav_path = Path(wav_path)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(wav_path)]
    if loudnorm:
        measured = _loudnorm_measure(wav_path, target_lufs, true_peak, lra)
        cmd += ["-af", apply_filter(measured, target_lufs, true_peak, lra)]
    cmd += codec_args(out_path, mp3_bitrate_kbps, sample_rate)
    subprocess.run(cmd, check=True, capture_output=True)
    return out_path


def export(
    samples: np.ndarray,
    sample_rate: int,
    out_path: str | Path,
    *,
    mp3_bitrate_kbps: int = 160,
    loudnorm: bool = False,
    target_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
    tmp_dir: str | Path | None = None,
) -> Path:
    """Write `samples` to .mp3 or .wav, optionally loudness-normalised.

    The rendered audio goes to a lossless WAV first; the only lossy step in the
    whole pipeline is this final encode.
    """
    out_path = Path(out_path)
    tmp_dir = Path(tmp_dir) if tmp_dir else out_path.parent
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_wav = tmp_dir / f".{out_path.stem}.render.wav"
    write_wav(samples, sample_rate, tmp_wav)
    try:
        return encode(
            tmp_wav, out_path,
            mp3_bitrate_kbps=mp3_bitrate_kbps,
            loudnorm=loudnorm,
            target_lufs=target_lufs,
            true_peak=true_peak,
            lra=lra,
            sample_rate=sample_rate,
        )
    finally:
        tmp_wav.unlink(missing_ok=True)


def export_stream(
    src_path: str | Path,
    out_paths: Sequence[str | Path],
    regions,
    splice_cfg,
    *,
    sample_rate: int,
    channels: int,
    mp3_bitrate_kbps: int = 160,
    loudnorm: bool = False,
    target_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
    clips=None,
    progress: Callable[[float], None] | None = None,
) -> int:
    """Render the edit straight into the deliverables. Returns frames written.

    `clips` is a `timeline.Clip` list, for an episode with audio added to it;
    the source and regions are then carried by the clips themselves. Without
    it this renders spans of `src_path`, which is what an episode nobody has
    added anything to still does, byte for byte.

    No temporary file: the render is piped into ffmpeg, which writes every
    output in `out_paths` from that one pass. This also makes the chain
    genuinely lossless until the encode -- the render used to go through a
    24-bit WAV on the way, which quantised it a second time for no reason.

    Normalising costs a second pass over the source, because `loudnorm` has to
    measure the whole episode before it can apply a single gain to it. Reading
    the source twice is cheaper than writing 1.2 GB and reading that back.
    """
    from .pcm import PcmSink
    from .splice import render_stream

    outputs = [Path(p) for p in out_paths]
    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)

    def render_into(sink, report=None) -> int:
        if clips is not None:
            from .splice import render_timeline
            return render_timeline(
                clips, sink, splice_cfg,
                sample_rate=sample_rate, channels=channels, progress=report,
            )
        return render_stream(
            src_path, sink, regions, splice_cfg,
            sample_rate=sample_rate, channels=channels, progress=report,
        )

    measured: dict = {}
    if loudnorm:
        # Pass one: measure. The audio goes to /dev/null; we want the numbers
        # ffmpeg prints on the way past.
        half = (lambda f: progress(0.5 * f)) if progress else None
        measuring = PcmSink(
            sample_rate, channels,
            ["-af", measure_filter(target_lufs, true_peak, lra), "-f", "null", "-"],
            label="loudness measurement", verbosity="info",
        )
        with measuring:
            render_into(measuring, half)
        measured = parse_measurement(measuring.stderr_text())

    args: list[str] = []
    for path in outputs:
        if loudnorm:
            args += ["-af", apply_filter(measured, target_lufs, true_peak, lra)]
        args += codec_args(path, mp3_bitrate_kbps, sample_rate)

    rest = None
    if progress:
        rest = (lambda f: progress(0.5 + 0.5 * f)) if loudnorm else progress
    encoding = PcmSink(
        sample_rate, channels, args,
        label=", ".join(p.name for p in outputs),
    )
    with encoding:
        return render_into(encoding, rest)
