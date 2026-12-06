#!/usr/bin/env python3
"""Blind listening test: can a human hear the joins at all?

The PRD's acceptance criterion is "95% of joins inaudible in blind listening".
Asking someone "does this sound clean?" cannot measure that -- they have no
baseline, so "I'm not sure" is the only honest answer.

This builds a file of numbered clips. Half contain a real join; half are
untouched original audio with no edit anywhere near them. They are shuffled,
and the answer key is written to a separate file that the listener does not
open. The listener writes down which numbers sounded edited, and
`--score "1,4,7"` turns that into two numbers:

    hit rate     - share of real joins they caught
    false alarms - share of clean controls they flagged anyway

If those two are close, the joins are inaudible: the listener is guessing.
A hit rate well above the false-alarm rate means the seams are audible and
section 9 needs more work.

    python scripts/ab_test.py EPISODE.podcut
    python scripts/ab_test.py EPISODE.podcut --score "2,5,9"
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from podcut.audio import decode                      # noqa: E402
from podcut.config import Settings                   # noqa: E402
from podcut.cutpoints import plan_removals           # noqa: E402
from podcut.envelope import Envelope                 # noqa: E402
from podcut.export import export                     # noqa: E402
from podcut.project import Project                   # noqa: E402
from podcut.splice import join_times, render         # noqa: E402

CLIP_S = 3.0
GAP_S = 1.2
FADE_S = 0.04


def _fade(clip: np.ndarray, sr: int) -> np.ndarray:
    n = max(1, int(sr * FADE_S))
    if len(clip) < 2 * n + 2:
        return clip
    clip = clip.copy()
    ramp = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n))).astype(np.float32)
    shape = (lambda r, c: r[:, None] if c.ndim == 2 else r)
    clip[:n] *= shape(ramp, clip[:n])
    clip[-n:] *= shape(ramp[::-1].copy(), clip[-n:])
    return clip


def _beep(sr: int, channels: int, n_beeps: int) -> np.ndarray:
    """n short beeps = clip number, so the listener never loses their place."""
    pieces = []
    n = int(sr * 0.09)
    tt = np.arange(n, dtype=np.float32) / sr
    tone = (0.10 * np.sin(2 * np.pi * 1200 * tt)).astype(np.float32)
    taper = int(sr * 0.012)
    ramp = np.ones(n, dtype=np.float32)
    edge = np.linspace(0, 1, taper, dtype=np.float32)
    ramp[:taper], ramp[-taper:] = edge, edge[::-1]
    tone = tone * ramp
    silence = np.zeros(int(sr * 0.11), dtype=np.float32)
    for i in range(n_beeps):
        pieces.append(tone)
        if i < n_beeps - 1:
            pieces.append(silence)
    out = np.concatenate(pieces)
    return np.repeat(out[:, None], channels, axis=1) if channels > 1 else out


def build(project: Project, n_each: int, seed: int) -> None:
    settings = Settings.from_env()
    transcript = project.load_transcript()
    edl = project.load_edl()

    samples, sr, _ = decode(project.original_path)
    channels = samples.shape[1] if samples.ndim == 2 else 1
    env = Envelope.from_samples(samples, sr)
    removals, regions, _ = plan_removals(edl.cuts, transcript, settings.splice, env)
    rendered = render(samples, sr, regions, settings.splice)
    joins = join_times(regions, settings.splice)

    rng = random.Random(seed)

    # Real joins: a clip of the EDITED audio centred on the seam.
    edited = [
        ("join", t, _fade(rendered[int((t - CLIP_S / 2) * sr) : int((t + CLIP_S / 2) * sr)], sr))
        for t in rng.sample(joins, min(n_each, len(joins)))
    ]

    # Controls: ORIGINAL audio, from spots far from every removal, centred on a
    # word so the speech density matches.
    safe = []
    for w in transcript.words:
        c = (w.start + w.end) / 2
        if c - CLIP_S / 2 < 0 or c + CLIP_S / 2 > transcript.duration:
            continue
        if all(abs(c - r.start) > CLIP_S and abs(c - r.end) > CLIP_S for r in removals):
            safe.append(c)
    controls = [
        ("control", c, _fade(samples[int((c - CLIP_S / 2) * sr) : int((c + CLIP_S / 2) * sr)], sr))
        for c in rng.sample(safe, min(n_each, len(safe)))
    ]

    clips = edited + controls
    rng.shuffle(clips)

    pieces, key = [], []
    gap = np.zeros(int(sr * GAP_S), dtype=np.float32)
    gap = np.repeat(gap[:, None], channels, axis=1) if channels > 1 else gap
    for i, (kind, at, audio) in enumerate(clips, start=1):
        if len(audio) < sr:
            continue
        pieces += [gap, _beep(sr, channels, i), gap, audio]
        key.append({"clip": i, "kind": kind, "at_seconds": round(float(at), 2)})
    pieces.append(gap)

    out = project.exports_dir / "blind-test.mp3"
    export(np.concatenate(pieces), sr, out, mp3_bitrate_kbps=192, tmp_dir=project.exports_dir)
    (project.root / "blind-test-key.json").write_text(json.dumps(key, indent=1))

    n_join = sum(1 for k in key if k["kind"] == "join")
    print(f"wrote {out}")
    print(f"  {len(key)} clips: {n_join} with a real join, {len(key) - n_join} with no edit")
    print(f"  answer key -> {project.root / 'blind-test-key.json'}  (do not open it)")
    print()
    print("  Each clip is announced by its own number in beeps: 1 beep = clip 1,")
    print("  4 beeps = clip 4. No counting needed. Each clip is 3 seconds of")
    print("  speech and any edit is in the middle of it.")
    print()
    print("  Write down the numbers that sounded edited, then run:")
    print(f'    python scripts/ab_test.py {project.root.name} --score "2,5,9"')


def score(project: Project, answer: str) -> None:
    key = json.loads((project.root / "blind-test-key.json").read_text())
    flagged = {int(x) for x in answer.replace(" ", "").split(",") if x}

    joins = [k for k in key if k["kind"] == "join"]
    controls = [k for k in key if k["kind"] == "control"]
    hits = sum(1 for k in joins if k["clip"] in flagged)
    false_alarms = sum(1 for k in controls if k["clip"] in flagged)

    hit_rate = hits / len(joins) * 100 if joins else 0
    fa_rate = false_alarms / len(controls) * 100 if controls else 0

    print(f"real joins caught:      {hits}/{len(joins)}  ({hit_rate:.0f}%)")
    print(f"clean clips flagged:    {false_alarms}/{len(controls)}  ({fa_rate:.0f}%)")
    print()
    margin = hit_rate - fa_rate
    if margin <= 10:
        print("VERDICT: the joins are inaudible. You flagged clean audio about as")
        print("often as real edits, which means you were guessing -- there is no")
        print("signal to hear. Section 9 is doing its job.")
    elif margin <= 35:
        print("VERDICT: mostly inaudible, but there is some signal. Worth raising")
        print("--tail-ms / --lead-in-ms a little and re-testing.")
    else:
        print("VERDICT: the joins ARE audible. Section 9 needs work before any UI.")
        print("Which clips you caught tells us where to look:")
    if margin > 10:
        for k in joins:
            if k["clip"] in flagged:
                print(f"  clip {k['clip']}: join at {k['at_seconds']}s in the edit")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("--n-each", type=int, default=4, help="clips of each kind")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--score", help='the clip numbers that sounded edited, e.g. "2,5,9"')
    args = ap.parse_args()

    project = Project.open(args.project)
    if args.score is not None:
        score(project, args.score)
    else:
        build(project, args.n_each, args.seed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
