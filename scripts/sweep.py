#!/usr/bin/env python3
"""Try several section 9 settings on one project and compare them numerically.

Decodes the audio once, then renders each candidate, so a sweep over a
10-minute episode takes seconds. This is the milestone 1 tuning loop.

    python scripts/sweep.py EPISODE.podcut
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from podcut.audio import decode                                       # noqa: E402
from podcut.cutpoints import (                                        # noqa: E402
    SpliceConfig, cut_bounds, pad_interval, plan_removals, snap_to_quiet,
)
from podcut.edl import merge_overlapping                              # noqa: E402
from podcut.envelope import Envelope                                  # noqa: E402
from podcut.project import Project                                    # noqa: E402
from podcut.splice import join_times, render                          # noqa: E402

# (tail_ms, lead_in_ms, snap_window_ms, crossfade_ms)
CANDIDATES = [
    (60, 40, 80, 15),      # the PRD's defaults
    (60, 40, 160, 15),
    (60, 40, 250, 15),
    (90, 60, 160, 25),
    (90, 60, 250, 40),
    (120, 80, 250, 40),
    (60, 40, 250, 60),
    (90, 60, 400, 40),
]


def evaluate(cfg, transcript, edl, samples, sr, env, rms_sorted, source_step):
    def pct(level: float) -> float:
        return float(np.searchsorted(rms_sorted, level) / max(1, len(rms_sorted)) * 100)

    pcts, moved = [], []
    for cut in merge_overlapping(edl.enabled, transcript):
        low, high = cut_bounds(cut, transcript)
        padded = pad_interval(low, high, cfg)
        if padded is None:
            continue
        a = snap_to_quiet(padded.start, low, padded.end, env, cfg.snap_window_s)
        b = snap_to_quiet(padded.end, a, high, env, cfg.snap_window_s)
        pcts += [pct(env.level_at(a)), pct(env.level_at(b))]
        moved += [abs(a - padded.start) * 1000, abs(b - padded.end) * 1000]

    removals, regions, skipped = plan_removals(edl.cuts, transcript, cfg, env)
    rendered = render(samples, sr, regions, cfg)

    steps = []
    for t in join_times(regions, cfg):
        i = int(t * sr)
        w = rendered[max(0, i - int(0.03 * sr)) : i + int(0.03 * sr)]
        if len(w) > 1:
            steps.append(float(np.abs(np.diff(w, axis=0)).max()) / source_step)

    steps = np.array(steps) if steps else np.array([0.0])
    moved_arr = np.array(moved) if moved else np.array([0.0])
    return {
        "median_pct": float(np.median(pcts)) if pcts else 0.0,
        "quiet_frac": float((np.array(pcts) < 10).mean() * 100) if pcts else 0.0,
        "saturated": float((moved_arr >= cfg.snap_window_ms - 1).mean() * 100),
        "worst_step": float(steps.max()),
        "over": int((steps > 1.0).sum()),
        "joins": len(steps),
        "skipped": len(skipped),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    args = ap.parse_args()

    project = Project.open(args.project)
    transcript = project.load_transcript()
    edl = project.load_edl()

    print(f"{project.root.name}: decoding once...")
    samples, sr, _ = decode(project.original_path)
    env = Envelope.from_samples(samples, sr)
    rms_sorted = np.sort(env.rms)
    source_step = float(np.percentile(np.abs(np.diff(samples, axis=0)), 99.9))
    print(f"{len(edl.enabled)} cuts over {transcript.duration / 60:.1f} min\n")

    header = (f"{'tail/lead/snap/xfade':<24} {'med %ile':>9} {'in silence':>11}"
              f" {'snap maxed':>11} {'worst step':>11} {'clicks':>8} {'skipped':>8}")
    print(header)
    print("-" * len(header))

    base = SpliceConfig()
    for tail, lead, snap, xf in CANDIDATES:
        cfg = replace(base, tail_ms=tail, lead_in_ms=lead,
                      snap_window_ms=snap, crossfade_ms=xf)
        r = evaluate(cfg, transcript, edl, samples, sr, env, rms_sorted, source_step)
        label = f"{tail}/{lead}/{snap}/{xf}"
        print(f"{label:<24} {r['median_pct']:>8.1f}  {r['quiet_frac']:>10.0f}%"
              f" {r['saturated']:>10.0f}% {r['worst_step']:>10.2f}x"
              f" {r['over']:>4}/{r['joins']:<3} {r['skipped']:>8}")

    print("\nmed %ile   = loudness at the cut point; lower is quieter, so better")
    print("in silence = share of cut points below the 10th percentile")
    print("snap maxed = share of points that wanted to move further than allowed")
    print("worst step = biggest jump at a seam vs the source's own 99.9th pct step")
    print("clicks     = joins whose step exceeds anything in the source")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
