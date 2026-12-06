"""Who is speaking, from the audio alone.

The PRD puts speaker labels at v1.1 and `Word.speaker` has been in the data
model since milestone 1, unused. This fills it in.

Two decisions worth knowing about:

* **sherpa-onnx, not pyannote.** The standard Python route needs a Hugging Face
  account, an access token and accepting gated terms on two models, and it
  pulls in torch -- about 2.5 GB. That would undo the one-command install.
  sherpa-onnx runs the same pyannote segmentation model, exported to ONNX and
  redistributed ungated, plus a speaker-embedding model: 36 MB together, no
  token, no torch.

* **Labelling is separate from listening.** `diarize()` needs the models and
  the audio; `label()` is pure arithmetic over turns and word timestamps. That
  split is what lets the hard part -- deciding which speaker a word belongs to
  when turns overlap -- be tested without a model or an audio file.

Diarization never affects where a cut lands. It is a label on a word, and the
splicing maths does not read it. The worst a wrong label can do is mislead the
AI pass or the reader, which is why nothing here is allowed to fail an import.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Sequence

from .transcript import Segment, Transcript, Word

ProgressFn = Callable[[float, str], None]

#: Where the two model files live. Downloaded by install.sh, or on first use.
DEFAULT_MODEL_DIR = Path.home() / ".cache" / "podcut" / "diarization"
SEGMENTATION_FILE = "segmentation.onnx"
EMBEDDING_FILE = "embedding.onnx"

#: Ungated release assets. Pinned by name; the SHAs are in requirements.lock.
SEGMENTATION_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
)
EMBEDDING_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/wespeaker_en_voxceleb_CAM++_LM.onnx"
)

SAMPLE_RATE = 16000

#: Labels stored in the transcript are canonical and positional: "Speaker 1" is
#: whoever talks most. Real names live in the project (speakers.json) and are
#: applied for display, so renaming someone never rewrites the transcript --
#: which the data model says is immutable once transcribed.
SPEAKER_PREFIX = "Speaker "


class DiarizationUnavailable(RuntimeError):
    """No models, or no sherpa-onnx. Everything else still works."""


@dataclass(frozen=True)
class Turn:
    """One stretch of one voice. Turns may overlap: people talk over each other."""

    start: float
    end: float
    speaker: int

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


def model_dir() -> Path:
    return Path(os.environ.get("PODCUT_DIARIZE_MODELS") or DEFAULT_MODEL_DIR)


def model_paths(directory: Path | None = None) -> tuple[Path, Path]:
    d = directory or model_dir()
    return d / SEGMENTATION_FILE, d / EMBEDDING_FILE


def models_present(directory: Path | None = None) -> bool:
    return all(p.is_file() and p.stat().st_size > 0 for p in model_paths(directory))


def available() -> bool:
    """Can we label speakers at all? Checked before offering it in the window."""
    if not models_present():
        return False
    try:
        import sherpa_onnx  # noqa: F401
    except ImportError:
        return False
    return True


# -- the model ------------------------------------------------------------


def diarize(
    audio_path: str | Path,
    cfg,
    progress: ProgressFn | None = None,
) -> list[Turn]:
    """Find who speaks when. Returns turns in start order.

    `cfg` is a `config.DiarizeConfig`. Raises `DiarizationUnavailable` if the
    models or the package are missing -- callers treat that as "no labels",
    never as a failed transcription.
    """
    try:
        import sherpa_onnx
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise DiarizationUnavailable(
            "sherpa-onnx is not installed; speaker labels are unavailable"
        ) from exc

    segmentation, embedding = model_paths()
    if not models_present():
        raise DiarizationUnavailable(
            f"speaker models are not in {model_dir()}; "
            "run ./install.sh, or scripts/get_diarization_models.py"
        )

    from .audio import decode
    from .transcribe import performance_cores

    threads = cfg.threads or performance_cores()
    sd = sherpa_onnx.OfflineSpeakerDiarization(
        sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(segmentation)
                ),
                num_threads=threads,
            ),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(embedding), num_threads=threads
            ),
            # A known speaker count beats guessing: see README section 8.
            clustering=sherpa_onnx.FastClusteringConfig(
                num_clusters=cfg.n_speakers if cfg.n_speakers > 0 else -1,
                threshold=cfg.threshold,
            ),
            min_duration_on=cfg.min_duration_on,
            min_duration_off=cfg.min_duration_off,
        )
    )

    samples, _, _ = decode(audio_path, sample_rate=SAMPLE_RATE, channels=1)

    def report(done: int, total: int) -> int:
        if progress and total:
            progress(done / total, "working out who is speaking")
        return 0

    result = sd.process(samples, callback=report if progress else None)
    return [
        Turn(start=float(s.start), end=float(s.end), speaker=int(s.speaker))
        for s in result.sort_by_start_time()
    ]


# -- labelling ------------------------------------------------------------


def speaker_names(turns: Sequence[Turn], names: dict[str, str] | None = None) -> dict[int, str]:
    """Cluster id -> display name, numbered by how much each voice speaks.

    Ordering by total talk time rather than by first appearance makes "Speaker
    1" the host on an interview show, which is both stable across re-runs and
    the guess a reader would make.
    """
    totals: dict[int, float] = {}
    for turn in turns:
        totals[turn.speaker] = totals.get(turn.speaker, 0.0) + turn.duration
    ranked = sorted(totals, key=lambda k: (-totals[k], k))
    out: dict[int, str] = {}
    for position, cluster in enumerate(ranked, start=1):
        default = f"Speaker {position}"
        out[cluster] = (names or {}).get(str(position), default)
    return out


def position_of(label: str | None) -> str | None:
    """"Speaker 3" -> "3". None for anything else, including a real name."""
    if not label or not label.startswith(SPEAKER_PREFIX):
        return None
    rest = label[len(SPEAKER_PREFIX):].strip()
    return rest if rest.isdigit() else None


def display_label(label: str | None, names: dict[str, str] | None) -> str | None:
    """The name to show for a canonical label, if one has been given."""
    if label is None:
        return None
    position = position_of(label)
    if position is None:
        return label
    return (names or {}).get(position) or label


def speaker_at(turns: Sequence[Turn], start: float, end: float) -> int | None:
    """Which speaker owns [start, end]: the one overlapping it most.

    Overlap, not midpoint. Turns can overlap each other where two people talk
    at once, and a word's own timestamps are only approximate, so the midpoint
    of a short word can land in the wrong turn while most of the word sits
    squarely in the right one.
    """
    best: int | None = None
    best_overlap = 0.0
    for turn in turns:
        overlap = min(turn.end, end) - max(turn.start, start)
        if overlap > best_overlap:
            best_overlap, best = overlap, turn.speaker
    return best


SNAP_WINDOW_S = 1.2
"""How far a handover may be moved to find the sentence boundary it belongs at."""


def _snap(
    words: Sequence[Word],
    sentence_starts: set[int],
    window: float = SNAP_WINDOW_S,
) -> list[Word]:
    """Move each handover to the sentence boundary it belongs at.

    A diarization boundary is accurate to a few hundred milliseconds and
    whisper's word times drift too, so a change of voice tends to land inside
    a sentence -- "whether it was pre" from one speaker and "-concert" from
    the other, which is nobody's reading of it.

    There is nothing finer to aim at: whisper gives words contiguous times
    inside a sentence, and on the real episode 90% of its word-to-word gaps
    are exactly zero, so a pause between words mostly does not exist to snap
    to. What does exist is the start of each sentence it heard. People hand
    over between sentences, so that is where a boundary within a second or so
    is moved to -- and failing that, to the longest gap nearby.
    """
    out = list(words)
    edges = [i for i in range(1, len(out)) if out[i].speaker != out[i - 1].speaker]
    if not edges:
        return out
    gaps = [0.0] + [max(0.0, out[i].start - out[i - 1].end) for i in range(1, len(out))]
    for n, edge in enumerate(edges):
        # Stay inside this turn: never step over the handover on either side.
        low = edges[n - 1] + 1 if n else 1
        high = edges[n + 1] - 1 if n + 1 < len(edges) else len(out) - 1
        near = [
            j for j in range(low, high + 1)
            if abs(out[j].start - out[edge].start) <= window
        ]
        sentences = [j for j in near if j in sentence_starts]
        if sentences:
            best = min(sentences, key=lambda j: (abs(j - edge), j))
        else:
            best = max(near, key=lambda j: (gaps[j], -abs(j - edge))) if near else edge
        if best == edge:
            continue
        # Hand the words between the two places to whoever now owns them.
        who = out[edge].speaker if best < edge else out[edge - 1].speaker
        for j in range(min(best, edge), max(best, edge)):
            out[j] = replace(out[j], speaker=who)
    return out


MIN_SPLIT_WORDS = 4
"""A sentence is only broken in two if both halves are at least this long."""


def _shares(
    word_ids: Sequence[int], by_id: dict[int, Word]
) -> list[tuple[list[int], str | None]]:
    """Split a sentence's words by voice, but only where it is worth doing.

    Whisper pays no attention to who is talking, so one of its sentences can
    hold a question and its answer -- labelling that by majority vote puts one
    name on two voices. But most of the time a few words credited to the other
    voice are just the boundary being approximate, and breaking the sentence
    there would be worse than ignoring them. So short stretches are given to
    the voice around them, and what survives is a genuine handover.
    """
    runs: list[tuple[list[int], str | None]] = []
    for word_id in word_ids:
        who = by_id[word_id].speaker if word_id in by_id else None
        if runs and runs[-1][1] == who:
            runs[-1][0].append(word_id)
        else:
            runs.append(([word_id], who))
    while len(runs) > 1:
        # The latest of the shortest, so that a sentence split evenly keeps
        # the voice that began it rather than the one that ended it.
        n = min(range(len(runs)), key=lambda i: (len(runs[i][0]), -i))
        if len(runs[n][0]) >= MIN_SPLIT_WORDS:
            break
        # Give it to the longer neighbour, then re-join anything that matches.
        left = len(runs[n - 1][0]) if n else -1
        right = len(runs[n + 1][0]) if n + 1 < len(runs) else -1
        into = n - 1 if left >= right else n + 1
        runs[into] = (
            sorted(runs[into][0] + runs[n][0]) if into < n
            else sorted(runs[n][0] + runs[into][0]),
            runs[into][1],
        )
        runs.pop(n)
        merged: list[tuple[list[int], str | None]] = []
        for ids, who in runs:
            if merged and merged[-1][1] == who:
                merged[-1][0].extend(ids)
            else:
                merged.append((list(ids), who))
        runs = merged
    return runs


def _part(
    seg_id: int,
    word_ids: Sequence[int],
    speaker: str | None,
    by_id: dict[int, Word],
) -> Segment:
    """One voice's share of a segment, timed from the words it kept."""
    kept = [by_id[i] for i in word_ids if i in by_id]
    return Segment(
        id=seg_id,
        word_ids=tuple(word_ids),
        start=min(w.start for w in kept) if kept else 0.0,
        end=max(w.end for w in kept) if kept else 0.0,
        speaker=speaker,
    )


def label(
    transcript: Transcript,
    turns: Sequence[Turn],
    names: dict[str, str] | None = None,
) -> Transcript:
    """A copy of `transcript` with `speaker` filled in on words and segments.

    A word no turn covers -- a word in music, or one whose timestamps drifted
    past the end of a turn -- inherits the previous word's speaker rather than
    becoming unlabelled, so one stray word cannot split a sentence in two.

    Segments are re-cut where the voice changes, because whisper's own
    segments ignore who is talking. Word ids and timings never change.
    """
    if not turns:
        return transcript

    display = speaker_names(turns, names)
    words: list[Word] = []
    previous: str | None = None
    for word in transcript.words:
        cluster = speaker_at(turns, word.start, word.end)
        who = display.get(cluster) if cluster is not None else None
        if who is None:
            who = previous
        previous = who
        words.append(replace(word, speaker=who))

    starts = {
        index
        for index, word in enumerate(words)
        if word.id in {s.word_ids[0] for s in transcript.segments if s.word_ids}
    }
    words = _snap(words, starts)
    by_id = {w.id: w for w in words}

    segments: list[Segment] = []
    for segment in transcript.segments:
        for ids, who in _shares(segment.word_ids, by_id):
            segments.append(_part(len(segments), ids, who, by_id))

    return replace(transcript, words=tuple(words), segments=tuple(segments))


def summary(transcript: Transcript) -> list[tuple[str, float, int]]:
    """(speaker, seconds, words) per voice, most talkative first.

    What the window shows so he can tell which label is whom before renaming
    them.
    """
    seconds: dict[str, float] = {}
    counts: dict[str, int] = {}
    for word in transcript.words:
        if not word.speaker:
            continue
        seconds[word.speaker] = seconds.get(word.speaker, 0.0) + word.duration
        counts[word.speaker] = counts.get(word.speaker, 0) + 1
    return sorted(
        ((who, seconds[who], counts[who]) for who in seconds),
        key=lambda row: -row[1],
    )


def rename(transcript: Transcript, names: dict[str, str] | None) -> Transcript:
    """A copy with the names he gave applied to words and segments.

    The stored transcript keeps canonical labels forever. This is for showing
    the words to someone else -- the AI pass -- so that an instruction like
    "cut where Dave rambles" is about the same person the transcript calls
    Dave.
    """
    if not names:
        return transcript
    return replace(
        transcript,
        words=tuple(
            replace(w, speaker=display_label(w.speaker, names)) for w in transcript.words
        ),
        segments=tuple(
            replace(s, speaker=display_label(s.speaker, names))
            for s in transcript.segments
        ),
    )
