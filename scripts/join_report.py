#!/usr/bin/env python3
"""Measure every join objectively, so section 9 can be tuned without re-listening.

"95% of joins inaudible in blind listening" is the real acceptance test, but it
is slow and subjective. The numbers here are a proxy that correlates with it:

  loudness at the cut point
      Where the cut landed, as a percentile of the whole episode's loudness
      distribution. A join in true silence sits in the low single digits. A
      join at the 40th percentile landed in the middle of a sound, and you will
      hear it.

  snap displacement
      How far the RMS snap had to move the point that padding chose. Large
      values mean the word timestamps are off and the snap is rescuing them --
      if most joins need the full +-80ms, that is the evidence that forced
      alignment (WhisperX) would help.

  step across the join
      Largest sample-to-sample jump in the rendered output at the seam,
      against the source's own typical jump. Above 1.0 means the splice
      created a discontinuity the source never had: a click.

    python scripts/join_report.py EPISODE.podcut
    python scripts/join_report.py EPISODE.podcut --tail-ms 90 --lead-in-ms 60
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from podcut.audio import decode                                  # noqa: E402
from podcut.config import Settings                               # noqa: E402
from podcut.cutpoints import (                                   # noqa: E402
    cut_bounds, edited_duration, pad_interval, snap_to_quiet,
)
from podcut.edl import merge_overlapping                          # noqa: E402
from podcut.envelope import Envelope                              # noqa: E402
from podcut.project import Project                                # noqa: E402
from podcut.splice import join_times, render                      # noqa: E402


def hms(seconds: float) -> str:
    m, s = divmod(int(round(seconds)), 60)
    return f"{m}:{s:02d}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("--tail-ms", type=float)
    ap.add_argument("--lead-in-ms", type=float)
    ap.add_argument("--snap-window-ms", type=float)
    ap.add_argument("--crossfade-ms", type=float)
    ap.add_argument("--limit", type=int, default=25, help="rows to print")
    args = ap.parse_args()

    project = Project.open(args.project)
    transcript = project.load_transcript()
    edl = project.load_edl()

    cfg = Settings.from_env().splice
    for name in ("tail_ms", "lead_in_ms", "snap_window_ms", "crossfade_ms"):
        value = getattr(args, name)
        if value is not None:
            cfg = replace(cfg, **{name: value})

    samples, sr, _ = decode(project.original_path)
    env = Envelope.from_samples(samples, sr)

    # Loudness distribution of the whole episode, for percentiles.
    rms_sorted = np.sort(env.rms)

    def percentile_of(level: float) -> float:
        return float(np.searchsorted(rms_sorted, level) / max(1, len(rms_sorted)) * 100)

    # Where is speech, and where is silence? Gives the reader a scale.
    speech_levels = [env.level_at((w.start + w.end) / 2) for w in transcript.words]
    speech_median = float(np.median(speech_levels)) if speech_levels else 0.0

    print(f"{project.root.name}: {transcript.n_words} words,"
          f" {hms(transcript.duration)}, {len(edl.enabled)} enabled cuts")
    print(f"settings: tail {cfg.tail_ms:.0f}ms / lead-in {cfg.lead_in_ms:.0f}ms"
          f" / snap +-{cfg.snap_window_ms:.0f}ms / crossfade {cfg.crossfade_ms:.0f}ms")
    print(f"median loudness during speech sits at the"
          f" {percentile_of(speech_median):.0f}th percentile\n")

    rows = []
    for cut in merge_overlapping(edl.enabled, transcript):
        low, high = cut_bounds(cut, transcript)
        padded = pad_interval(low, high, cfg)
        if padded is None:
            continue
        a = snap_to_quiet(padded.start, low, padded.end, env, cfg.snap_window_s)
        b = snap_to_quiet(padded.end, a, high, env, cfg.snap_window_s)
        rows.append({
            "t": a,
            "text": transcript.text_between(cut.start_word_id, cut.end_word_id),
            "pct_in": percentile_of(env.level_at(a)),
            "pct_out": percentile_of(env.level_at(b)),
            "moved_in": (a - padded.start) * 1000,
            "moved_out": (b - padded.end) * 1000,
        })

    # Render once so the step across each seam can be measured for real.
    from podcut.cutpoints import plan_removals

    removals, regions, skipped = plan_removals(edl.cuts, transcript, cfg, env)
    rendered = render(samples, sr, regions, cfg)
    source_step = float(np.percentile(np.abs(np.diff(samples, axis=0)), 99.9))
    out_times = join_times(regions, cfg)

    def step_at(t: float) -> float:
        i = int(t * sr)
        w = rendered[max(0, i - int(0.03 * sr)) : i + int(0.03 * sr)]
        if len(w) < 2:
            return 0.0
        return float(np.abs(np.diff(w, axis=0)).max())

    steps = [step_at(t) / source_step if source_step else 0.0 for t in out_times]

    print(f"{'at':>7}  {'in':>5} {'out':>5}  {'moved':>13}  {'step':>5}  text")
    print(f"{'':>7}  {'%ile':>5} {'%ile':>5}  {'in/out (ms)':>13}  {'xsrc':>5}")
    print("-" * 78)
    for r in rows[: args.limit]:
        text = r["text"]
        if len(text) > 26:
            text = text[:23] + "..."
        print(f"{hms(r['t']):>7}  {r['pct_in']:5.1f} {r['pct_out']:5.1f}"
              f"  {r['moved_in']:+6.0f}/{r['moved_out']:+6.0f}"
              f"  {'':>5}  {text}")
    if len(rows) > args.limit:
        print(f"... and {len(rows) - args.limit} more")

    if rows:
        pin = np.array([r["pct_in"] for r in rows])
        pout = np.array([r["pct_out"] for r in rows])
        both = np.concatenate([pin, pout])
        moved = np.abs(np.array([r["moved_in"] for r in rows] + [r["moved_out"] for r in rows]))
        maxed = float((moved >= cfg.snap_window_ms - 1).mean() * 100)

        print(f"\ncut points, as a percentile of episode loudness:")
        print(f"  median {np.median(both):.1f}   75th {np.percentile(both, 75):.1f}"
              f"   90th {np.percentile(both, 90):.1f}   worst {both.max():.1f}")
        print(f"  landed below the 10th percentile (i.e. in silence):"
              f" {float((both < 10).mean() * 100):.0f}% of points")
        print(f"\nsnap displacement: median {np.median(moved):.0f}ms,"
              f" {maxed:.0f}% of points hit the +-{cfg.snap_window_ms:.0f}ms limit")
        if maxed > 25:
            print("  ^ a lot of points want to move further than the window allows."
                  "\n    Try a wider --snap-window-ms, and treat this as evidence that"
                  "\n    forced alignment would improve the word timestamps.")

    if steps:
        arr = np.array(steps)
        print(f"\nstep across each join, relative to the source's own 99.9th-percentile step:")
        print(f"  median {np.median(arr):.2f}x   worst {arr.max():.2f}x"
              f"   over 1.0x: {int((arr > 1.0).sum())} of {len(arr)}")
        if arr.max() <= 1.0:
            print("  no join exceeds a step the source already contains: no clicks.")

    print(f"\n{hms(transcript.duration)} -> {hms(edited_duration(regions, cfg))}"
          f"  ({len(regions) - 1} joins, {len(skipped)} cuts skipped)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
