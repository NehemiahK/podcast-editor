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
import re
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


SENTENCE_END = re.compile(r"[.?!…][\"')\]]*$")


def sentence_starts(words: Sequence[Word]) -> set[int]:
    """Indices where a new sentence begins, by the transcript's own punctuation.

    Whisper punctuates conversational speech unevenly -- on the real episode
    the median sentence is 12 words but the longest runs to 425, because in
    some stretches it simply stops putting full stops in. So these are a
    guide, not a grammar. They are still the only boundary a reader
    recognises, and the only one worth moving a speaker label to.

    This used to use the start of each whisper *segment* instead. There were
    1085 of those against 349 real sentences, they mostly do not fall at the
    end of a sentence, and aiming at them is what left most handovers in the
    middle of a phrase.
    """
    return {0} | {
        i
        for i in range(1, len(words))
        if SENTENCE_END.search(words[i - 1].text.strip())
    }


def _runs(items: Sequence[int], who: Callable[[int], str | None]):
    """Consecutive items grouped by who owns them."""
    out: list[tuple[list[int], str | None]] = []
    for item in items:
        key = who(item)
        if out and out[-1][1] == key:
            out[-1][0].append(item)
        else:
            out.append(([item], key))
    return out


def _collapse(
    runs: list[tuple[list[int], str | None]], minimum: int
) -> list[tuple[list[int], str | None]]:
    """Absorb runs shorter than `minimum` into their longer neighbour.

    Most of the time a few words credited to the other voice are just the
    boundary being approximate, and acting on them would be worse than
    ignoring them. What survives is a genuine handover.
    """
    while len(runs) > 1:
        # The latest of the shortest, so that an even split keeps the voice
        # that began rather than the one that ended.
        n = min(range(len(runs)), key=lambda i: (len(runs[i][0]), -i))
        if len(runs[n][0]) >= minimum:
            break
        left = len(runs[n - 1][0]) if n else -1
        right = len(runs[n + 1][0]) if n + 1 < len(runs) else -1
        into = n - 1 if left >= right else n + 1
        runs[into] = (
            runs[into][0] + runs[n][0] if into < n else runs[n][0] + runs[into][0],
            runs[into][1],
        )
        runs.pop(n)
        merged: list[tuple[list[int], str | None]] = []
        for ids, key in runs:
            if merged and merged[-1][1] == key:
                merged[-1][0].extend(ids)
            else:
                merged.append((list(ids), key))
        runs = merged
    return runs


MIN_RUN_WORDS = 10
"""How long a voice must hold the floor inside one sentence to be believed.

Measured on the real episode, where the model proposes 234 runs. 43 of them
are under ten words, and only 4 of those 43 are bounded by a full stop or a
pause at both ends -- the rest read like "when that that | is | frustrated",
a one-word change of voice in the middle of a phrase. Raising this to ten
absorbs them while still keeping 95% of the handovers the audio corroborates.
Fourteen would be prettier again and starts losing real ones.
"""

MIN_SENTENCE_WORDS = 4
"""Below this, a sentence is too short to say who holds it, so it is left be.

Separate from `MIN_RUN_WORDS` on purpose. The median sentence here is 12
words, so one shared threshold of ten would switch settling off for half of
them; but three words split two-and-one is genuinely no evidence.
"""

MIN_PAUSE_S = 0.2
"""A gap this long counts as a boundary, the same as a full stop does."""


def pauses(words: Sequence[Word], least: float = MIN_PAUSE_S) -> set[int]:
    """Indices preceded by an audible gap.

    A change of voice across a real silence is corroborated by the audio, so
    `_settle` must not be allowed to absorb it however short it is. Treating
    the gap as a boundary is what keeps it: there is then no sentence
    containing it for the absorbing to happen inside of.

    Most word-to-word gaps here are exactly zero -- whisper hands out
    contiguous times within a phrase -- so this finds 502 of them in 11,001
    words, against 348 full stops.
    """
    return {
        i
        for i in range(1, len(words))
        if words[i].start - words[i - 1].end > least
    }


def _settle(
    words: Sequence[Word],
    starts: set[int],
    minimum: int = MIN_RUN_WORDS,
    least: int = MIN_SENTENCE_WORDS,
) -> list[Word]:
    """Give each sentence to the voice that holds it.

    This is the part `_snap` cannot do. A diarization boundary is accurate to
    a few hundred milliseconds, so a change of voice lands inside a sentence
    -- "the editors are going to | decide what fits in", which is one person
    talking, labelled as two. Moving that boundary to the nearest sentence
    start is the right idea, but a sentence here is 12 words and ten seconds
    long, and `_snap` is searching a window of 1.2s. It never had anything to
    aim at, so 58% of handovers on the real episode split a phrase in half.

    So work a whole sentence at a time, with no window at all: a voice that
    only holds a few words of it loses them to the voice around it. Genuine
    handovers survive, including several inside one of whisper's 400-word
    pseudo-sentences, because a real turn is longer than `minimum` -- and any
    handover across an audible pause survives whatever its length, because
    `pauses` makes that a boundary too.
    """
    out = list(words)
    bounds = sorted(starts | pauses(words) | {0, len(out)})
    for first, stop in zip(bounds, bounds[1:]):
        # Splitting three words two-and-one tells you nothing about who holds
        # them, and absorbing on that basis would overrule the model for no
        # reason.
        if stop - first < least:
            continue
        for indices, who in _collapse(
            _runs(range(first, stop), lambda i: out[i].speaker), minimum
        ):
            for i in indices:
                out[i] = replace(out[i], speaker=who)
    return out


SNAP_WINDOW_S = 1.2
"""How far a surviving handover may be moved to reach a boundary."""


def _snap(
    words: Sequence[Word],
    starts: set[int],
    window: float = SNAP_WINDOW_S,
) -> list[Word]:
    """Nudge a handover `_settle` kept onto the nearest boundary.

    What is left after `_settle` is a real change of voice whose position is
    still approximate by a word or two. Where a sentence start or a pause sits
    within `window`, that is a better place for it than the middle of a word.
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
        sentences = [j for j in near if j in starts]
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
"""A segment is only broken in two if both halves are at least this long."""


def _shares(
    word_ids: Sequence[int], by_id: dict[int, Word]
) -> list[tuple[list[int], str | None]]:
    """Split a whisper segment's words by voice, where it is worth doing.

    Whisper pays no attention to who is talking, so one of its segments can
    hold a question and its answer -- labelling that by majority vote puts one
    name on two voices. `_settle` has already decided the word labels by then,
    so this mostly just follows them; it stays as the guard for a segment that
    straddles a sentence boundary and so was settled in two halves.
    """
    return _collapse(
        _runs(word_ids, lambda i: by_id[i].speaker if i in by_id else None),
        MIN_SPLIT_WORDS,
    )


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

    Labels are then settled a sentence at a time and the surviving handovers
    nudged onto a boundary, and segments are re-cut where the voice changes,
    because whisper's own segments ignore who is talking. Word ids and
    timings never change.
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

    starts = sentence_starts(words)
    words = _snap(_settle(words, starts), starts)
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
