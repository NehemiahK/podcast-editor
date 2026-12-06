#!/usr/bin/env python3
"""Build an EDL from unambiguous filler words, with no LLM involved.

Two uses:

  * A no-API-key way to exercise the splicing path on a real episode, which is
    what milestone 1 is for: real speech, real word boundaries, real joins.
  * A baseline to compare the AI pass against. If the AI misses fillers this
    finds, or proposes far more cuts than this does, that is worth knowing.

Only words that are filler in every context are matched. "like" and "you know"
are deliberately excluded -- they are usually load-bearing, and judging them is
the LLM's job, not a word list's.

    python scripts/filler_cuts.py EPISODE.podcut            # write edl.json
    python scripts/filler_cuts.py EPISODE.podcut --dry-run   # just count
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from podcut.edl import EDL, Cut, merge_overlapping   # noqa: E402
from podcut.project import Project                    # noqa: E402
from podcut.transcript import Transcript              # noqa: E402

# Filler in any context. Hebrew equivalents included, plus the spellings
# Whisper tends to produce for them when forced into English.
FILLERS = {
    "um", "umm", "ummm", "uh", "uhh", "uhhh", "er", "err", "erm", "ah", "ahh",
    "eh", "ehh", "hmm", "hm", "hmmm", "mm", "mmm", "mhm", "uhm",
    "אה", "אהה", "אמ", "אממ", "אמממ", "עם",
}

_STRIP = re.compile(r"^[\W_]+|[\W_]+$", re.UNICODE)


def normalise(text: str) -> str:
    return _STRIP.sub("", text).lower()


def find_fillers(transcript: Transcript) -> list[Cut]:
    cuts: list[Cut] = []
    for word in transcript.words:
        if normalise(word.text) in FILLERS:
            cuts.append(
                Cut.new(word.id, word.id, "user", "filler", f"filler {word.text!r}")
            )
    return cuts


def find_doubled_words(transcript: Transcript) -> list[Cut]:
    """"the the" -> cut the first one. An unambiguous stumble.

    A run of THREE or more is left alone. "wait wait wait wait" is emphasis,
    not a stumble, and cutting it changes what the speaker is recorded as
    saying -- the one thing the standing rules forbid. Telling emphasis from a
    stumble needs context that a word list does not have, so where it is
    ambiguous this defers to the LLM pass (or to the human) rather than
    guessing.
    """
    cuts: list[Cut] = []
    words = transcript.words

    # Group consecutive identical words into runs.
    runs: list[list] = []
    for word in words:
        n = normalise(word.text)
        if (
            runs
            and normalise(runs[-1][-1].text) == n
            and word.start - runs[-1][-1].end < 0.4
        ):
            runs[-1].append(word)
        else:
            runs.append([word])

    for run in runs:
        if len(run) != 2:
            continue                      # 1 = normal, 3+ = emphasis
        first = run[0]
        n = normalise(first.text)
        if not n or len(n) < 2 or n in FILLERS:
            continue
        cuts.append(Cut.new(first.id, first.id, "user", "retake", f"doubled {first.text!r}"))
    return cuts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("--dry-run", action="store_true", help="report, do not write edl.json")
    ap.add_argument("--no-doubled", action="store_true", help="fillers only")
    args = ap.parse_args()

    project = Project.open(args.project)
    transcript = project.load_transcript()

    fillers = find_fillers(transcript)
    doubled = [] if args.no_doubled else find_doubled_words(transcript)
    cuts = merge_overlapping([*fillers, *doubled], transcript)

    removed = sum(
        transcript.span_seconds(c.start_word_id, c.end_word_id) for c in cuts
    )
    print(f"{transcript.n_words} words, {transcript.duration / 60:.1f} min")
    print(f"  {len(fillers)} filler words")
    print(f"  {len(doubled)} doubled words")
    print(f"  -> {len(cuts)} cuts after merging, {removed:.1f}s of speech")

    counts = Counter(normalise(transcript.word(c.start_word_id).text) for c in fillers)
    if counts:
        top = ", ".join(f"{w} x{n}" for w, n in counts.most_common(8))
        print(f"  most common: {top}")

    if args.dry_run:
        return 0

    project.save_edl(EDL(cuts=cuts))
    print(f"\nwrote {len(cuts)} cuts to {project.edl_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
