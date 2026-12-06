"""Audio -> Transcript with word-level timestamps.

Backend is pluggable. Two are implemented:

* **whisper.cpp** (`PODCUT_ASR_BACKEND=whisper.cpp`), through pywhispercpp.
  Runs on the GPU via Metal on Apple Silicon, which is where this app lives.
  The default, because it is the faster one by a wide margin -- see README
  section 8 for the measurements that settled it.
* **faster-whisper**, which runs CTranslate2 on the CPU. Kept as the fallback
  and the reference: every quality number in the README was measured against
  it, and it is what runs anywhere that is not a Mac.

Two deliberate choices here:

* Audio is decoded by OUR ffmpeg (podcut.audio.decode) and handed to
  faster-whisper as a numpy array, rather than letting it open the file
  itself. faster-whisper decodes via PyAV, whose `av.open(...,
  metadata_errors=...)` call breaks on PyAV 15+. Decoding ourselves sidesteps
  that version coupling entirely and means one audio path for the whole
  project.
* On Apple Silicon, CTranslate2 has an experimental Metal backend
  (device="mps"), which is substantially faster than CPU but only supports
  float32. resolve_device() below keeps that pairing valid.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Callable

from .audio import decode, probe
from .config import WhisperConfig
from .transcript import Segment, Transcript, Word

ProgressFn = Callable[[float, str], None]

# What faster-whisper wants when handed an array.
WHISPER_SAMPLE_RATE = 16000


def resolve_device(device: str, compute_type: str) -> tuple[str, str, str | None]:
    """Return (device, compute_type, note) with an invalid pairing corrected.

    CTranslate2's Metal (mps) backend only supports float32. Silently sending
    int8 there fails at load time with a message that does not mention the
    cause, so correct it here and say so.
    """
    if device == "mps" and compute_type != "float32":
        return (
            "mps",
            "float32",
            f"compute_type {compute_type!r} is not supported on mps; using float32",
        )
    return device, compute_type, None

def performance_cores() -> int:
    """How many threads CTranslate2 should get.

    Not every core. On Apple Silicon the efficiency cores make transcription
    *slower*: measured on an M1, the same job ran at 3.7x realtime on the four
    performance cores and 2.0x when all eight were used -- the fast cores end
    up waiting on the slow ones at every layer boundary. CTranslate2's own
    default is the total count, so this is worth overriding.
    """
    for key in ("hw.perflevel0.physicalcpu", "hw.perflevel0.logicalcpu"):
        try:
            out = subprocess.run(["sysctl", "-n", key], capture_output=True,
                                 text=True, check=True).stdout.strip()
            if out.isdigit() and int(out) > 0:
                return int(out)
        except Exception:
            pass
    return max(1, (os.cpu_count() or 4) // 2)


# A "word" that is only punctuation should not become its own cuttable token.
_PUNCT_ONLY = re.compile(r"^[\s\.,!\?;:\-–—…\"'“”‘’]+$")


#: Set when the import should happen somewhere other than this process --
#: on a hosted deployment, a GPU container that exists for the two minutes it
#: is needed and then stops costing anything. None means do it here, which is
#: what his Mac does and what every test does unless it says otherwise.
#:
#: The hook takes the same arguments and returns the same pair as the
#: function below, so "run it elsewhere" is a substitution rather than a
#: second code path. Nothing in this package knows what is on the other end;
#: deploy/modal_app.py is the only file that does.
_WORKER = None


def set_worker(worker) -> None:
    """Run imports through `worker` instead of in this process. None undoes it."""
    global _WORKER
    _WORKER = worker


def worker() -> object | None:
    return _WORKER


def transcribe_and_label(
    audio_path: str,
    whisper: WhisperConfig,
    diarize_cfg,
    progress: ProgressFn | None = None,
) -> tuple[Transcript, str | None]:
    """Transcribe, then label who is speaking. Returns (transcript, note).

    The note is for the case that matters most: speaker labels are a bonus, and
    a missing model, an unreadable one or a crash inside onnxruntime must cost
    the labels and nothing else. An episode he can edit without knowing who
    said what beats an import that failed.

    Transcription gets the first three quarters of the progress bar because it
    takes about three times as long as the labelling.

    When a worker has been registered with `set_worker`, the whole job is
    handed to it instead. Both halves go together on purpose: diarization
    wants the same audio and the same GPU that transcription just finished
    with, so splitting them would mean sending the episode twice.
    """
    if _WORKER is not None:
        return _WORKER(audio_path, whisper, diarize_cfg, progress)

    from .diarize import DiarizationUnavailable, diarize, label

    def phase(lo: float, hi: float):
        def report(frac: float, msg: str) -> None:
            if progress:
                progress(lo + (hi - lo) * max(0.0, min(1.0, frac)), msg)
        return report

    transcript = transcribe(audio_path, whisper, phase(0.0, 0.75))
    if not diarize_cfg.enabled:
        return transcript, None

    try:
        turns = diarize(audio_path, diarize_cfg, phase(0.78, 1.0))
    except DiarizationUnavailable as exc:
        return transcript, str(exc)
    except Exception as exc:  # onnxruntime, a corrupt model, anything
        return transcript, f"speaker labels failed ({type(exc).__name__}: {exc})"

    # Canonical labels only. Real names are a display concern, applied from the
    # project's speakers.json, so renaming never touches the transcript.
    labelled = label(transcript, turns)
    n = len({w.speaker for w in labelled.words if w.speaker})
    if progress:
        progress(1.0, f"{n} {'voice' if n == 1 else 'voices'}")
    return labelled, None


def transcribe(
    audio_path: str,
    cfg: WhisperConfig,
    progress: ProgressFn | None = None,
) -> Transcript:
    if cfg.backend in ("whisper.cpp", "whispercpp"):
        return _transcribe_whisper_cpp(audio_path, cfg, progress)
    if cfg.backend == "faster-whisper":
        return _transcribe_faster_whisper(audio_path, cfg, progress)
    raise ValueError(
        f"unknown ASR backend {cfg.backend!r}. "
        "Implemented: 'whisper.cpp', 'faster-whisper'."
    )


#: Where a sentence ends, for grouping words into readable paragraphs.
_SENTENCE_END = re.compile(r"[.?!]['\"\u201d\u2019)\]]*$")

#: whisper.cpp hands back one piece per word, with no sentence structure, so
#: the grouping faster-whisper gives for free has to be rebuilt. A segment
#: ends at punctuation, at a long pause, or when it has simply gone on too
#: long -- the same three things that make a paragraph in print.
_MAX_SEGMENT_WORDS = 22
_SEGMENT_GAP_S = 0.8


def _group_into_segments(words: list[Word]) -> list[Segment]:
    segments: list[Segment] = []
    current: list[Word] = []

    def flush() -> None:
        if current:
            segments.append(
                Segment(
                    id=len(segments),
                    word_ids=tuple(w.id for w in current),
                    start=current[0].start,
                    end=current[-1].end,
                    speaker=None,
                )
            )
            current.clear()

    for word in words:
        if current and word.start - current[-1].end > _SEGMENT_GAP_S:
            flush()
        current.append(word)
        if _SENTENCE_END.search(word.text) or len(current) >= _MAX_SEGMENT_WORDS:
            flush()
    flush()
    return segments


def _transcribe_whisper_cpp(
    audio_path: str, cfg: WhisperConfig, progress: ProgressFn | None
) -> Transcript:
    try:
        from pywhispercpp.model import Model
    except ImportError as exc:
        raise RuntimeError(
            "whisper.cpp is not installed. Run ./install.sh again, or set "
            "PODCUT_ASR_BACKEND=faster-whisper to use the CPU backend."
        ) from exc

    info = probe(audio_path)

    def report(frac: float, msg: str) -> None:
        if progress:
            progress(max(0.0, min(1.0, frac)), msg)

    # 0 is greedy, 1 is beam search. Beam is the default here for the same
    # reason it is on the other backend: greedy changes about 8% of the words.
    strategy = 1 if cfg.beam_size > 1 else 0
    threads = cfg.cpu_threads or performance_cores()
    report(0.0, f"loading {cfg.model} on the GPU (Metal, {threads} threads)")
    model = Model(
        cfg.model,
        params_sampling_strategy=strategy,
        n_threads=threads,
        print_realtime=False,
        print_progress=False,
        print_timestamps=False,
        # whisper.cpp prints thirty lines of buffer sizes on load. False here
        # means "do not redirect", which is the opposite of what it sounds
        # like; a sink is what actually silences it.
        redirect_whispercpp_logs_to=os.devnull,
    )

    report(0.01, "decoding audio")
    samples, _, _ = decode(audio_path, sample_rate=WHISPER_SAMPLE_RATE, channels=1)
    total = info.duration or (len(samples) / WHISPER_SAMPLE_RATE)

    def heard(segment) -> None:
        if total:
            report(0.02 + 0.96 * (segment.t1 / 100.0 / total),
                   f"transcribing {_hms(segment.t1 / 100.0)}")

    report(0.02, "transcribing")
    pieces = model.transcribe(
        samples,
        language=cfg.language or "auto",
        new_segment_callback=heard,
        token_timestamps=True,
        # One piece per word, split on words rather than on tokens -- without
        # this, "recountings" comes back as "recount" + "ings", two words he
        # would have to select separately.
        max_len=1,
        split_on_word=True,
        beam_search={"beam_size": cfg.beam_size, "patience": -1.0},
        initial_prompt=cfg.initial_prompt or "",
    )

    words: list[Word] = []
    for piece in pieces:
        text = piece.text.strip()
        if not text or _PUNCT_ONLY.match(text):
            continue
        start = piece.t0 / 100.0           # whisper.cpp counts in centiseconds
        end = piece.t1 / 100.0
        if end <= start:
            end = start + 0.01
        words.append(Word(id=len(words) + 1, text=text, start=start, end=end))

    if not words:
        raise RuntimeError(
            "transcription produced no words. Check the file has audible speech."
        )

    report(1.0, f"{len(words)} words")
    return Transcript(
        audio_path=audio_path,
        duration=total or words[-1].end,
        sample_rate=info.sample_rate,
        channels=info.channels,
        language=cfg.language or "unknown",
        model=f"whisper.cpp:{cfg.model}@metal",
        words=tuple(words),
        segments=tuple(_group_into_segments(words)),
    )


def _transcribe_faster_whisper(
    audio_path: str, cfg: WhisperConfig, progress: ProgressFn | None
) -> Transcript:
    from faster_whisper import WhisperModel

    info = probe(audio_path)
    device, compute_type, note = resolve_device(cfg.device, cfg.compute_type)

    def report(frac: float, msg: str) -> None:
        if progress:
            progress(max(0.0, min(1.0, frac)), msg)

    if note:
        report(0.0, note)
    threads = cfg.cpu_threads or performance_cores()
    report(0.0, f"loading {cfg.model} on {device} ({compute_type}, {threads} threads)")
    model = WhisperModel(
        cfg.model, device=device, compute_type=compute_type, cpu_threads=threads
    )

    # Decode ourselves: one audio path for the project, and no dependency on
    # faster-whisper's PyAV version. Whisper wants 16 kHz mono float32.
    report(0.01, "decoding audio")
    samples, _, _ = decode(audio_path, sample_rate=WHISPER_SAMPLE_RATE, channels=1)

    report(0.02, "transcribing")
    segments_iter, asr_info = model.transcribe(
        samples,
        language=cfg.language,
        beam_size=cfg.beam_size,
        word_timestamps=True,
        vad_filter=cfg.vad_filter,
        condition_on_previous_text=cfg.condition_on_previous_text,
        initial_prompt=cfg.initial_prompt,
    )

    total = info.duration or getattr(asr_info, "duration", 0.0) or 0.0
    words: list[Word] = []
    segments: list[Segment] = []
    next_word_id = 1

    for seg_index, seg in enumerate(segments_iter):
        seg_word_ids: list[int] = []
        for w in getattr(seg, "words", None) or []:
            text = (w.word or "").strip()
            if not text or _PUNCT_ONLY.match(text):
                continue
            start = float(w.start)
            end = float(w.end)
            if end <= start:
                # Whisper occasionally emits a zero-length word; give it 10ms so
                # the cut-point maths never divides by a zero-width span.
                end = start + 0.01
            words.append(
                Word(
                    id=next_word_id,
                    text=text,
                    start=start,
                    end=end,
                    speaker=None,
                    confidence=float(getattr(w, "probability", 1.0) or 1.0),
                )
            )
            seg_word_ids.append(next_word_id)
            next_word_id += 1

        if not seg_word_ids:
            continue

        segments.append(
            Segment(
                id=seg_index,
                word_ids=tuple(seg_word_ids),
                start=float(seg.start),
                end=float(seg.end),
                speaker=None,
            )
        )

        if total:
            report(0.02 + 0.96 * (float(seg.end) / total), f"transcribing {_hms(seg.end)}")

    if not words:
        raise RuntimeError(
            "transcription produced no words. Check the file has audible speech, "
            "and try PODCUT_VAD_FILTER=0 if it is a quiet recording."
        )

    report(1.0, f"{len(words)} words")

    return Transcript(
        audio_path=audio_path,
        duration=total or words[-1].end,
        sample_rate=info.sample_rate,
        channels=info.channels,
        language=getattr(asr_info, "language", cfg.language or "unknown"),
        model=f"{cfg.backend}:{cfg.model}@{device}/{compute_type}",
        words=tuple(words),
        segments=tuple(segments),
    )


def _hms(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60:d}:{seconds % 60:02d}"
