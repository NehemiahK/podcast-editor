"""ffmpeg-backed audio I/O.

Everything in between is uncompressed PCM in a numpy array -- the source is
decoded once and encoded once, so no intermediate step is lossy.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

#: What this project will try to read. ffmpeg handles all of them, video
#: containers included -- a recording that arrived as a .mov has audio in it.
#: One list, so the window's drop zone, its Open dialog and the import
#: endpoint can never disagree about what counts as an episode.
AUDIO_SUFFIXES = frozenset(
    {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".mp4", ".mov", ".aiff", ".aif"}
)


class FFmpegMissing(RuntimeError):
    pass


def bundled_ffmpeg() -> str | None:
    """The ffmpeg that came in with the Python packages, if there is one.

    imageio-ffmpeg ships a static ffmpeg binary in its wheel. That is what
    lets the installer work on a Mac with no Homebrew: asking someone
    non-technical to paste a shell command to install a package manager, so
    that it can install a program, is where an install stops being possible.
    It ships ffmpeg only -- `probe` below copes without ffprobe.
    """
    try:
        import imageio_ffmpeg
    except ImportError:
        return None
    try:
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    return exe if exe and Path(exe).exists() else None


def require_ffmpeg() -> tuple[str, str | None]:
    """(ffmpeg, ffprobe or None). ffmpeg is required; ffprobe is a bonus.

    A system ffmpeg wins when there is one: it is the real thing, kept up to
    date, and it brings ffprobe with it.
    """
    ffmpeg = shutil.which("ffmpeg") or bundled_ffmpeg()
    if not ffmpeg:
        raise FFmpegMissing(
            "ffmpeg is required but was not found.\n"
            "  macOS:  run the installer again, or brew install ffmpeg\n"
            "  Debian: sudo apt install ffmpeg"
        )
    # Only trust a system ffprobe. The bundled ffmpeg has no sibling, and a
    # mismatched pair is worse than none.
    return ffmpeg, shutil.which("ffprobe")


@dataclass(frozen=True)
class AudioInfo:
    path: str
    duration: float
    sample_rate: int
    channels: int
    codec: str
    bit_rate: int | None

    @property
    def mp3_bitrate_kbps(self) -> int:
        """A sensible MP3 bitrate for this source, clamped to the PRD's 128-192."""
        if self.bit_rate:
            kbps = int(round(self.bit_rate / 1000.0))
            return min(192, max(128, kbps))
        return 160


def probe(path: str | Path) -> AudioInfo:
    _, ffprobe = require_ffmpeg()
    if ffprobe is None:
        return _probe_with_av(path)
    out = subprocess.run(
        [
            ffprobe, "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=sample_rate,channels,codec_name,bit_rate:format=duration,bit_rate",
            "-of", "json",
            str(path),
        ],
        capture_output=True, text=True, check=True,
    ).stdout
    data = json.loads(out)
    streams = data.get("streams") or []
    if not streams:
        raise ValueError(f"no audio stream found in {path}")
    s = streams[0]
    fmt = data.get("format", {})

    bit_rate = s.get("bit_rate") or fmt.get("bit_rate")
    return AudioInfo(
        path=str(path),
        duration=float(fmt.get("duration") or 0.0),
        sample_rate=int(s["sample_rate"]),
        channels=int(s["channels"]),
        codec=s.get("codec_name", "unknown"),
        bit_rate=int(bit_rate) if bit_rate else None,
    )


def _probe_with_av(path: str | Path) -> AudioInfo:
    """The same answers, read through PyAV instead of ffprobe.

    PyAV is already here -- faster-whisper depends on it -- and it links
    ffmpeg's own libraries, so this is the same code reading the same file,
    just not as a subprocess.
    """
    import av

    with av.open(str(path)) as container:
        if not container.streams.audio:
            raise ValueError(f"no audio stream found in {path}")
        stream = container.streams.audio[0]
        codec = stream.codec_context
        duration = float(container.duration) / av.time_base if container.duration else 0.0
        if not duration and stream.duration and stream.time_base:
            duration = float(stream.duration * stream.time_base)
        return AudioInfo(
            path=str(path),
            duration=duration,
            sample_rate=int(codec.sample_rate or 0),
            channels=int(getattr(codec, "channels", 0) or 0),
            codec=codec.name or "unknown",
            bit_rate=int(stream.bit_rate or container.bit_rate or 0) or None,
        )


def decode(
    path: str | Path, sample_rate: int | None = None, channels: int | None = None
) -> tuple[np.ndarray, int, int]:
    """Decode to float32 samples, shape (n,) mono or (n, channels).

    The source sample rate and channel count are preserved unless overridden,
    per PRD section 9 ("keep the original sample rate").
    """
    ffmpeg, _ = require_ffmpeg()
    info = probe(path)
    sr = sample_rate or info.sample_rate
    ch = channels or info.channels

    proc = subprocess.run(
        [
            ffmpeg, "-v", "error", "-nostdin",
            "-i", str(path),
            "-map", "0:a:0",
            "-f", "f32le", "-acodec", "pcm_f32le",
            "-ar", str(sr), "-ac", str(ch),
            "-",
        ],
        capture_output=True, check=True,
    )
    buf = np.frombuffer(proc.stdout, dtype="<f4")
    if ch > 1:
        usable = (len(buf) // ch) * ch
        samples = buf[:usable].reshape(-1, ch)
    else:
        samples = buf
    return np.ascontiguousarray(samples), sr, ch


def write_wav(samples: np.ndarray, sample_rate: int, path: str | Path) -> Path:
    """Write float32 samples as a 24-bit WAV -- lossless, and small enough."""
    ffmpeg, _ = require_ffmpeg()
    channels = samples.shape[1] if samples.ndim == 2 else 1
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    subprocess.run(
        [
            ffmpeg, "-v", "error", "-nostdin", "-y",
            "-f", "f32le", "-ar", str(sample_rate), "-ac", str(channels),
            "-i", "-",
            "-acodec", "pcm_s24le",
            str(path),
        ],
        input=np.ascontiguousarray(samples, dtype="<f4").tobytes(),
        check=True, capture_output=True,
    )
    return path


def decode_window(
    path: str | Path, start_s: float, end_s: float
) -> tuple[np.ndarray, int, int]:
    """Decode only [start_s, end_s] of a file, at its own rate and channels.

    ffmpeg seeks rather than decoding from the top, so a preview out of a
    70-minute episode costs the same as one out of a 30-second clip.
    """
    ffmpeg, _ = require_ffmpeg()
    info = probe(path)
    start_s = max(0.0, start_s)
    duration = max(0.0, end_s - start_s)
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin",
         "-ss", f"{start_s:.4f}", "-t", f"{duration:.4f}",
         "-i", str(path), "-map", "0:a:0",
         "-f", "f32le", "-acodec", "pcm_f32le",
         "-ar", str(info.sample_rate), "-ac", str(info.channels), "-"],
        capture_output=True, check=True,
    )
    buf = np.frombuffer(proc.stdout, dtype="<f4")
    if info.channels > 1:
        usable = (len(buf) // info.channels) * info.channels
        samples = buf[:usable].reshape(-1, info.channels)
    else:
        samples = buf
    return np.ascontiguousarray(samples), info.sample_rate, info.channels
