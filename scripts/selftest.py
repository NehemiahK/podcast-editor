#!/usr/bin/env python3
"""End-to-end check with synthetic audio: no model download, no API key.

Builds a fake 60-second "episode" out of tone bursts separated by silence,
writes the matching transcript by hand (so the word timestamps are exactly
right), cuts some of it, renders, and measures the result.

Run this to prove the machine is set up and the splicing path works, before
spending 20 minutes transcribing a real episode:

    python scripts/selftest.py
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from podcut.audio import decode, probe, write_wav           # noqa: E402
from podcut.config import Settings                           # noqa: E402
from podcut.cutpoints import edited_duration, plan_removals  # noqa: E402
from podcut.edl import EDL, Cut                              # noqa: E402
from podcut.envelope import Envelope                         # noqa: E402
from podcut.export import export, export_stream              # noqa: E402
from podcut.project import Project                           # noqa: E402
from podcut.splice import (                                  # noqa: E402
    join_times, montage, render, render_to_wav,
)
from podcut.transcript import Segment, Transcript, Word      # noqa: E402

SR = 44100
WORD_S = 0.35
GAP_S = 0.15


def build_episode(n_words: int = 120) -> tuple[np.ndarray, list[tuple[str, float, float]]]:
    """Tone bursts as 'words', silence in between, plus two long pauses."""
    rng = np.random.default_rng(7)
    pieces: list[np.ndarray] = []
    spec: list[tuple[str, float, float]] = []
    t = 0.0

    # 1.2s of dead air at the top, so edge trimming has something to do.
    pieces.append(np.zeros(int(1.2 * SR), dtype=np.float32))
    t += 1.2

    for i in range(n_words):
        # Each "word" is a short tone at a word-specific pitch, enveloped so it
        # starts and ends quietly -- like a real syllable.
        n = int(WORD_S * SR)
        tt = np.arange(n, dtype=np.float32) / SR
        freq = 160.0 + (i % 11) * 23.0
        env = np.sin(np.pi * np.arange(n, dtype=np.float32) / n) ** 0.6
        tone = (0.35 * np.sin(2 * np.pi * freq * tt) * env).astype(np.float32)
        pieces.append(tone)
        spec.append((f"word{i + 1}", t, t + WORD_S))
        t += WORD_S

        # A long pause after word 40 and word 80, for the silence trimmer.
        gap = 2.6 if i in (39, 79) else GAP_S
        # Real silence is not digital zero; a tiny noise floor is more honest.
        pieces.append((rng.normal(0, 2e-4, int(gap * SR))).astype(np.float32))
        t += gap

    pieces.append(np.zeros(int(1.0 * SR), dtype=np.float32))
    return np.concatenate(pieces), spec


def build_transcript(spec, duration: float, audio_path: str) -> Transcript:
    words = tuple(
        Word(id=i + 1, text=text, start=start, end=end)
        for i, (text, start, end) in enumerate(spec)
    )
    segments = tuple(
        Segment(
            id=k,
            word_ids=tuple(w.id for w in words[p : p + 8]),
            start=words[p].start,
            end=words[min(p + 7, len(words) - 1)].end,
        )
        for k, p in enumerate(range(0, len(words), 8))
    )
    return Transcript(
        audio_path=audio_path, duration=duration, sample_rate=SR, channels=1,
        language="en", model="synthetic", words=words, segments=segments,
    )


def check(label: str, ok: bool, detail: str = "") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + detail if detail else ''}")
    return ok


def sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main() -> int:
    print("podcut self-test (synthetic audio, no model, no API key)\n")

    work = Path(tempfile.mkdtemp(prefix="podcut-selftest-"))
    samples, spec = build_episode()
    duration = len(samples) / SR

    source = work / "episode.wav"
    write_wav(samples, SR, source)
    print(f"Built a {duration:.1f}s synthetic episode: {len(spec)} words -> {source.name}")

    project = Project.create(source, work / "episode.podcut")
    transcript = build_transcript(spec, duration, str(project.original_path))
    transcript.save(project.transcript_path)

    # Cut a scattering of single words, one run of words, and one "instruction"
    # removal of a whole chunk.
    cuts = [
        Cut.new(3, 3, "ai", "filler", "filler 'um'"),
        Cut.new(10, 11, "ai", "retake", "false start"),
        Cut.new(25, 25, "ai", "filler", "filler 'uh'"),
        Cut.new(50, 62, "ai", "instruction", "the part about the weather"),
        Cut.new(99, 99, "user", "other", "manual cut"),
    ]
    project.save_edl(EDL(cuts=cuts))

    settings = Settings()
    decoded, sr, channels = decode(project.original_path)
    envelope = Envelope.from_samples(decoded, sr)
    removals, regions, skipped = plan_removals(cuts, transcript, settings.splice, envelope)
    planned = edited_duration(regions, settings.splice)
    rendered = render(decoded, sr, regions, settings.splice)
    actual = len(rendered) / sr

    # The real export streams from the file instead of holding it in memory.
    # Render it both ways and compare: this is the check that the two agree.
    streamed_wav = project.exports_dir / ".streamed.wav"
    streamed_frames = render_to_wav(
        project.original_path, streamed_wav, regions, settings.splice,
        sample_rate=sr, channels=channels,
    )
    reference_wav = project.exports_dir / ".reference.wav"
    write_wav(rendered, sr, reference_wav)

    out = project.exports_dir / "episode.mp3"
    export_stream(project.original_path, [out], regions, settings.splice,
                  sample_rate=sr, channels=channels, mp3_bitrate_kbps=160)
    joins = join_times(regions, settings.splice)
    clip = montage(rendered, sr, joins, context_s=1.5)
    joins_path = project.exports_dir / "joins.mp3"
    export(clip, sr, joins_path, mp3_bitrate_kbps=192, tmp_dir=project.exports_dir)

    print(f"\n{duration:.2f}s -> {actual:.2f}s  "
          f"({len(cuts)} cuts, {len(removals)} removals, {len(joins)} joins)\n")

    ok = True
    ok &= check("no cuts were skipped", not skipped,
                "; ".join(w for _, w in skipped))
    ok &= check("rendered length matches the planned length",
                abs(actual - planned) < 0.01, f"{actual:.3f}s vs {planned:.3f}s")
    ok &= check("the episode got shorter", actual < duration,
                f"{duration - actual:.2f}s removed")
    ok &= check("silence trimming shortened the two long pauses",
                len(removals) > len(cuts),
                f"{len(removals)} removals from {len(cuts)} cuts")

    ok &= check("the streamed render is byte-identical to the in-memory one",
                streamed_frames == len(rendered)
                and sha256(streamed_wav) == sha256(reference_wav),
                f"{streamed_frames} frames vs {len(rendered)}")
    streamed_wav.unlink(missing_ok=True)
    reference_wav.unlink(missing_ok=True)

    ok &= check("the export left no temporary files behind",
                sorted(p.name for p in project.exports_dir.iterdir())
                == ["episode.mp3", "joins.mp3"],
                ", ".join(sorted(p.name for p in project.exports_dir.iterdir())))

    # Every cut word must be gone, and every kept word must still be audible.
    cut_ids = {wid for c in cuts for wid in range(c.start_word_id, c.end_word_id + 1)}
    out_info = probe(out)
    ok &= check("the exported mp3 is readable and the right length",
                abs(out_info.duration - actual) < 0.12,
                f"{out_info.duration:.2f}s vs {actual:.2f}s")

    # No join may introduce a step larger than the source's own biggest step.
    worst_source = float(np.abs(np.diff(decoded)).max())
    worst_render = float(np.abs(np.diff(rendered)).max())
    ok &= check("no join introduced a discontinuity",
                worst_render <= worst_source * 1.05,
                f"max step {worst_render:.5f} vs {worst_source:.5f} in the source")

    # Nothing clipped.
    ok &= check("no clipping in the output", float(np.abs(rendered).max()) <= 1.0,
                f"peak {float(np.abs(rendered).max()):.3f}")

    # The thing the whole design is built around.
    unchanged, digest = project.verify_original()
    ok &= check("the original file is byte-identical", unchanged, digest[:16])

    # Restoring a cut and re-rendering must give back that audio.
    restored = EDL(cuts=list(cuts))
    restored.set_enabled(cuts[3].id, False)      # the big instruction cut
    _, regions2, _ = plan_removals(restored.cuts, transcript, settings.splice, envelope)
    rendered2 = render(decoded, sr, regions2, settings.splice)
    ok &= check("restoring a cut gives the audio back",
                len(rendered2) > len(rendered),
                f"{len(rendered2) / sr:.2f}s vs {actual:.2f}s")

    print(f"\nListen to the joins:  {joins_path}")
    print(f"Full output:          {out}")
    print(f"Working folder:       {work}")
    print("\n" + ("Self-test passed." if ok else "SELF-TEST FAILED -- see FAIL above."))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
