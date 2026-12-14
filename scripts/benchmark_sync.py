"""Offline clock checks. With files, match board runs by ordinal from the first shared run."""
import argparse
from itertools import combinations
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frame_timeline import Timeline, frames
from sync_clock import PATTERN_MS, Event, fit


def synthetic(offset_ms, drift_ppm):
    batches = []
    for start in range(0, 601, 120):
        t = float(start)
        batch = []
        for delay in (0, *PATTERN_MS):
            t += delay / 1000
            ref = t + offset_ms / 1000 + drift_ppm * t / 1e6
            batch.append((Event(t, ref + .16), Event(ref, ref)))
        batches.append(batch)
    result = fit(batches, batches[-1][-1][0].received)
    result["initial_correction_ms"] = round(result["correction_ms"] - result["anchor_s"] * result["drift_ppm"] / 1000, 2)
    return result


def recorded(files):
    timelines = []
    for path in files:
        timeline = Timeline()
        for frame in frames(path):
            timeline.push(frame)
        timelines.append(timeline)
    results = []
    for a, b in combinations(range(len(files)), 2):
        ref, local = timelines[a], timelines[b]
        if len(local.runs) != len(ref.runs) or not local.runs or local.resets or ref.resets:
            raise ValueError("Files need equal numbers of complete boards and continuous timestamps")
        runs = [list(zip(x, y)) for x, y in zip(local.runs, ref.runs)]
        row = fit(runs, runs[-1][-1][0].received)
        for key in ("age_s", "lag_ms"):
            del row[key]  # offline decode time says nothing about network delay
        results.append(dict(reference=str(files[a]), camera=str(files[b]), **row))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args()
    if args.files and not 2 <= len(args.files) <= 4:
        parser.error("Provide two to four recordings, or none for synthetic checks")
    print(json.dumps(recorded(args.files) if args.files else [synthetic(400, ppm) for ppm in (-50, 50)], indent=2))
