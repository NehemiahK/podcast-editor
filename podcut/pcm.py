"""Streaming PCM in and out of ffmpeg, a chunk at a time.

`audio.decode` holds a whole episode in memory: 70 minutes of 48 kHz stereo is
about 1.6 GB as float32, and the pipeline used to keep two of those alive at
once (the source and the rendered copy). That is fine on a developer's machine
and not fine on an 8 GB laptop.

Nothing in the edit actually needs random access to the audio. Cuts are made in
time order, so a single forward pass over the file is enough -- read the parts
we keep, skip the parts we do not, and hand each chunk straight to the encoder.
These two classes are that pass. Memory stays flat at the chunk size (a couple
of megabytes) however long the episode is.

Both wrap ffmpeg rather than reimplementing anything: the reader is
`ffmpeg -i file -f f32le -` read in pieces, the writer is the same in reverse.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Sequence

import numpy as np

from .audio import require_ffmpeg

#: Frames per read. 1 << 16 at 48 kHz is ~1.4 s, or 512 KB of stereo float32 --
#: big enough that the per-chunk overhead disappears, small enough to ignore.
CHUNK_FRAMES = 1 << 16


class PcmError(RuntimeError):
    pass


def _reshape(buf: np.ndarray, channels: int) -> np.ndarray:
    if channels > 1:
        usable = (len(buf) // channels) * channels
        return buf[:usable].reshape(-1, channels)
    return buf


class PcmReader:
    """Sequential float32 frames from an audio file.

    A frame is one sample across all channels, so positions here match indices
    into the array `audio.decode` would have returned.

    Use as a context manager. `read` and `skip` only ever move forward; at end
    of file both simply return less than asked, which is the same clamping the
    in-memory slicing did.
    """

    def __init__(self, path: str | Path, sample_rate: int, channels: int):
        self.path = Path(path)
        self.sample_rate = sample_rate
        self.channels = channels
        self.position = 0  # frames consumed so far
        self.at_eof = False
        self._frame_bytes = channels * 4
        self._proc: subprocess.Popen | None = None
        self._err = None

    def __enter__(self) -> "PcmReader":
        ffmpeg, _ = require_ffmpeg()
        # stderr to a file, not a pipe: with the pipe unread, a chatty failure
        # could fill the buffer and deadlock us mid-read.
        self._err = tempfile.TemporaryFile()
        self._proc = subprocess.Popen(
            [
                ffmpeg, "-v", "error", "-nostdin",
                "-i", str(self.path),
                "-map", "0:a:0",
                "-f", "f32le", "-acodec", "pcm_f32le",
                "-ar", str(self.sample_rate), "-ac", str(self.channels),
                "-",
            ],
            stdout=subprocess.PIPE,
            stderr=self._err,
        )
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _stderr_text(self) -> str:
        if self._err is None:
            return ""
        try:
            self._err.seek(0)
            return self._err.read().decode("utf-8", "replace").strip()
        except Exception:
            return ""

    def read(self, n_frames: int) -> np.ndarray:
        """The next `n_frames` frames, or fewer at end of file."""
        empty = _reshape(np.empty(0, dtype=np.float32), self.channels)
        if self.at_eof:
            return empty
        if self._proc is None or self._proc.stdout is None:
            raise PcmError("reader is not open")
        if n_frames <= 0:
            return empty

        want = n_frames * self._frame_bytes
        raw = self._proc.stdout.read(want)
        out = _reshape(np.frombuffer(raw, dtype="<f4"), self.channels)
        self.position += len(out)

        if len(raw) < want:
            # Short read means ffmpeg is done. Check how it finished *here*,
            # while the distinction still matters: a truncated decode and a
            # genuine end of file look identical from one frame later.
            self.at_eof = True
            self._finish()
        return out

    def _finish(self) -> None:
        """Reap ffmpeg after it has run out of audio, and insist it succeeded."""
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.stdout is not None:
            proc.stdout.close()
        code = proc.wait()
        if code != 0:
            raise PcmError(f"ffmpeg failed to decode {self.path.name}: {self._stderr_text()}")

    def skip(self, n_frames: int) -> int:
        """Discard `n_frames` without keeping them. Returns how many it got."""
        got = 0
        while got < n_frames:
            chunk = self.read(min(CHUNK_FRAMES, n_frames - got))
            if len(chunk) == 0:
                break
            got += len(chunk)
        return got

    def seek_to(self, frame: int) -> int:
        """Move forward to absolute `frame`. Backwards is not possible."""
        if frame < self.position:
            raise PcmError(
                f"cannot rewind a stream (at frame {self.position}, asked for {frame})"
            )
        self.skip(frame - self.position)
        return self.position

    def close(self) -> None:
        """Stop reading. An unfinished decode is ended, not treated as a failure.

        An export usually ends before the audio does -- the last thing cut is
        often the outro -- so ffmpeg is still mid-file with a pipe nobody is
        reading. Shutting that down produces a broken pipe and a non-zero exit
        on its way out, which is us closing the door, not a decode that failed.
        A decode that really failed is caught in `read`, at the short read.
        """
        proc, self._proc = self._proc, None
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
            if proc.stdout is not None:
                proc.stdout.close()
            proc.wait()
        if self._err is not None:
            self._err.close()
            self._err = None


class PcmSink:
    """Stream float32 frames into ffmpeg, which writes whatever you ask for.

    `output_args` is everything after the input -- codecs and filenames, or
    `-f null -` to throw the audio away and keep only what ffmpeg says about it,
    which is how the loudness measurement pass works. One ffmpeg invocation can
    take several outputs, so an export writes the MP3 and the WAV from a single
    render.

    Nothing is buffered: the deliverable is being written while the source is
    still being read.
    """

    def __init__(
        self,
        sample_rate: int,
        channels: int,
        output_args: Sequence[str],
        *,
        label: str = "output",
        verbosity: str = "error",
    ):
        self.sample_rate = sample_rate
        self.channels = channels
        self.output_args = list(output_args)
        self.label = label
        self.verbosity = verbosity
        self.frames = 0
        self._proc: subprocess.Popen | None = None
        self._err = None

    def __enter__(self) -> "PcmSink":
        ffmpeg, _ = require_ffmpeg()
        self._err = tempfile.TemporaryFile()
        self._proc = subprocess.Popen(
            [
                ffmpeg, "-v", self.verbosity, "-nostdin", "-y",
                "-f", "f32le", "-ar", str(self.sample_rate), "-ac", str(self.channels),
                "-i", "-",
                *self.output_args,
            ],
            stdin=subprocess.PIPE,
            stderr=self._err,
        )
        return self

    def __exit__(self, *exc) -> None:
        self.close(check=exc[0] is None)

    def write(self, samples: np.ndarray) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise PcmError(f"sink for {self.label} is not open")
        if len(samples) == 0:
            return
        try:
            self._proc.stdin.write(np.ascontiguousarray(samples, dtype="<f4").tobytes())
        except BrokenPipeError:
            # ffmpeg gave up mid-render. Out of disk is the likely reason, and
            # its own message says which, so pass that on rather than a broken
            # pipe nobody can act on.
            self._proc.wait()
            raise PcmError(f"ffmpeg stopped writing {self.label}: {self.stderr_text()}")
        self.frames += len(samples)

    def stderr_text(self) -> str:
        """What ffmpeg said. The loudness pass reads its measurements here."""
        if self._err is None:
            return ""
        try:
            self._err.seek(0)
            return self._err.read().decode("utf-8", "replace").strip()
        except Exception:
            return ""

    def close(self, check: bool = True) -> None:
        """Finish the output. The stderr capture stays readable afterwards."""
        proc, self._proc = self._proc, None
        if proc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
            code = proc.wait()
            if check and code != 0:
                raise PcmError(f"ffmpeg failed to write {self.label}: {self.stderr_text()}")


class PcmWriter(PcmSink):
    """A `PcmSink` that writes a 24-bit WAV: lossless, and the common case."""

    def __init__(self, path: str | Path, sample_rate: int, channels: int):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(
            sample_rate, channels,
            ["-acodec", "pcm_s24le", str(self.path)],
            label=self.path.name,
        )
