"""Compare detection models and follow settings on a Touchline camera during play.

The AI Director rates every picture of the camera's stream about once a second,
whatever the phone used to steer. An experiment takes a few variants (a model, some
tuning numbers, or both), switches the phone from one to the next in blocks of a few
minutes and keeps the ratings of each block apart. No two blocks see the same play, so
the variants take turns in a new random order every round; a difference only means
something after several rounds.

A rating counts only while the phone confirms that it runs the variant, follows play
by itself and the picture arrives. The first seconds after a switch are left out (the
model loads, the gimbal settles). Stopping puts back the model and numbers from before.
"""
import csv
import json
import random
import re
import threading
import time

import camera_control

SETTLE_S = 15.0           # after a switch: not rated
BLOCK_MIN_S, BLOCK_MAX_S = 60, 900
MIN_SAMPLES = 20          # a block with fewer ratings is thrown away
MAX_VARIANTS = 8
LOG_FILE = None           # set by the app; one row per finished block
LOG_FIELDS = ("time", "camera", "variant", "detector", "tuning", "score", "ball_pct", "play_pct", "samples",
              "skipped", "seconds")
_LABEL = re.compile(r"[^\x00-\x1f]{1,32}")

_lock = threading.RLock()
_runs = {}                # cam -> experiment (running or finished; the last one stays for reading)
_shuffle = random.shuffle  # replaced in tests


def _clean_variants(cam, variants):
    if not isinstance(variants, list) or not 2 <= len(variants) <= MAX_VARIANTS:
        raise ValueError(f"Give 2 to {MAX_VARIANTS} variants to compare")
    offered = (camera_control.get_reports().get(cam) or {}).get("models")
    cleaned, labels = [], set()
    for item in variants:
        if not isinstance(item, dict):
            raise ValueError("Each variant is an object with a label")
        label = item.get("label")
        if not isinstance(label, str) or not _LABEL.fullmatch(label.strip()):
            raise ValueError("Each variant needs a label of 1 to 32 characters")
        label = label.strip()
        if label in labels:
            raise ValueError(f"Two variants are called '{label}'")
        labels.add(label)
        detector = item.get("detector")
        if detector is not None:
            if not isinstance(detector, str) or not (detector == "" or camera_control._MODEL_NAME.fullmatch(detector)):
                raise ValueError(f"{label}: not a valid model name")
            if detector and offered is not None and detector not in offered:
                raise ValueError(f"{label}: the phone has no model named '{detector}'")
        tuning = camera_control._named_numbers(item.get("tuning") or {}, f"{label}: tuning")
        if detector is None and not tuning:
            raise ValueError(f"{label}: give a model, tuning numbers, or both")
        cleaned.append({"label": label, "detector": detector, "tuning": tuning})
    return cleaned


def _apply(run, variant):
    """Switch the phone to one variant; what a variant leaves open is as before the experiment."""
    cam, before = run["cam"], run["before"]
    if run["uses_detector"]:
        camera_control.set_detector(cam, before["detector"] if variant["detector"] is None else variant["detector"])
    if run["keys"]:
        changes = {key: before["tuning"].get(key) for key in run["keys"]}
        changes.update(variant["tuning"])
        camera_control.set_tuning(cam, changes)


def start(cam, variants, block_s, now=None):
    now = time.time() if now is None else now
    if type(block_s) not in (int, float) or not BLOCK_MIN_S <= block_s <= BLOCK_MAX_S:
        raise ValueError(f"A block lasts {BLOCK_MIN_S} to {BLOCK_MAX_S} seconds")
    variants = _clean_variants(cam, variants)
    with _lock:
        if (_runs.get(cam) or {}).get("running"):
            raise ValueError("An experiment is already running on this camera")
        run = {"cam": cam, "variants": variants, "block_s": float(block_s), "running": True, "started": now,
               "before": {"detector": camera_control.get_detector(cam), "tuning": camera_control.get_tuning(cam)},
               "uses_detector": any(v["detector"] is not None for v in variants),
               "keys": sorted({key for v in variants for key in v["tuning"]}),
               "results": {v["label"]: [] for v in variants}, "queue": [], "note": ""}
        _runs[cam] = run
        _next_block(run, now)
    return status(cam, now)


def _next_block(run, now):
    if not run["queue"]:
        order = list(range(len(run["variants"])))
        _shuffle(order)
        # The variant that just ran does not go first again.
        if len(order) > 1 and run.get("current") == order[0]:
            order.append(order.pop(0))
        run["queue"] = order
    run["current"] = run["queue"].pop(0)
    run["block_start"] = now
    run["samples"] = []
    run["skipped"] = 0
    run["last"] = 0.0
    _apply(run, run["variants"][run["current"]])


def _confirmed(variant, run, report):
    """Does the phone say it runs this variant? Returns why not, or ''."""
    if not (report.get("control") or {}).get("tracking"):
        return "Follow play is off on the phone"
    problem = report.get("detector_problem")
    if problem:
        return f"Analysis unavailable: {problem}"
    if run["uses_detector"]:
        wanted = run["before"]["detector"] if variant["detector"] is None else variant["detector"]
        active = report.get("detector")
        if wanted is not None and active != (wanted or "vision"):
            return f"the phone runs {active or 'no model'} instead of {wanted or 'Apple built-in'}"
    active = report.get("tuning_active") or {}
    for key, value in variant["tuning"].items():
        if key not in active or abs(active[key] - value) > 1e-6:
            return f"the phone did not take {key} = {value:g}"
    return ""


def add(cam, rated, report, now=None):
    """One AI Director rating of this camera's picture, with the phone's newest report."""
    now = time.time() if now is None else now
    with _lock:
        run = _runs.get(cam)
        if not run or not run["running"]:
            return
        run["heard"] = now
        if now - run["block_start"] >= run["block_s"]:
            _finish_block(run, now)
            _next_block(run, now)
            return
        if now - run["block_start"] < SETTLE_S or now - run["last"] < 0.5:
            return
        run["last"] = now
        score = rated.get("score")
        variant = run["variants"][run["current"]]
        problem = _confirmed(variant, run, report)
        if not rated.get("online") or type(score) not in (int, float):
            problem = "no picture from the camera's stream"
        if problem:
            run["skipped"] += 1
            run["note"] = problem
            return
        run["note"] = ""
        ball = (rated.get("ball") or {}).get("part") or 0
        play = (rated.get("action") or {}).get("part") or 0
        run["samples"].append((float(score), ball > 0, float(play)))


def _finish_block(run, now):
    samples, variant = run["samples"], run["variants"][run["current"]]
    if len(samples) < MIN_SAMPLES:
        return
    count = len(samples)
    block = {"score": round(sum(s[0] for s in samples) / count, 1),
             "ball_pct": round(100 * sum(1 for s in samples if s[1]) / count),
             "play_pct": round(100 * sum(s[2] for s in samples) / count),
             "samples": count, "skipped": run["skipped"]}
    run["results"][variant["label"]].append(block)
    if LOG_FILE is None:
        return
    new = not LOG_FILE.exists()
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), "camera": run["cam"],
                         "variant": variant["label"], "detector": "" if variant["detector"] is None else variant["detector"],
                         "tuning": json.dumps(variant["tuning"], sort_keys=True), **block,
                         "seconds": round(now - run["block_start"])})


def stop(cam, now=None):
    """End the experiment and put the phone back to the model and numbers from before."""
    now = time.time() if now is None else now
    with _lock:
        run = _runs.get(cam)
        if not run or not run["running"]:
            return status(cam, now)
        _finish_block(run, now)
        run["running"] = False
        run["stopped"] = now
        before = run["before"]
        if run["uses_detector"]:
            camera_control.set_detector(cam, before["detector"])
        if run["keys"]:
            camera_control.set_tuning(cam, {key: before["tuning"].get(key) for key in run["keys"]})
    return status(cam, now)


def status(cam, now=None):
    """The table for the dashboard: every variant with its blocks so far, best average first."""
    now = time.time() if now is None else now
    with _lock:
        run = _runs.get(cam)
        if not run:
            return None
        rows = []
        for variant in run["variants"]:
            blocks = run["results"][variant["label"]]
            row = {"label": variant["label"], "detector": variant["detector"], "tuning": dict(variant["tuning"]),
                   "blocks": len(blocks), "score": None}
            if blocks:
                scores = [b["score"] for b in blocks]
                row.update(score=round(sum(scores) / len(scores), 1), low=min(scores), high=max(scores),
                           ball_pct=round(sum(b["ball_pct"] for b in blocks) / len(blocks)),
                           play_pct=round(sum(b["play_pct"] for b in blocks) / len(blocks)))
            rows.append(row)
        rows.sort(key=lambda row: (row["score"] is None, -(row["score"] or 0)))
        result = {"running": run["running"], "block_s": run["block_s"], "variants": rows,
                  "rounds": min(len(blocks) for blocks in run["results"].values()),
                  "minutes": round(((now if run["running"] else run.get("stopped", now)) - run["started"]) / 60, 1)}
        if run["running"]:
            passed = now - run["block_start"]
            result.update(current=run["variants"][run["current"]]["label"],
                          left_s=max(0, round(run["block_s"] - passed)), settling=passed < SETTLE_S,
                          rated=len(run["samples"]), skipped=run["skipped"], note=run["note"])
            if now - run.get("heard", run["started"]) > 10:
                result["note"] = "no ratings arrive: switch on the AI Director and the camera's stream"
        return result


def statuses(now=None):
    with _lock:
        cams = list(_runs)
    return {cam: status(cam, now) for cam in cams}


def reset():
    with _lock:
        _runs.clear()
