"""AI Director: runs ai_director_worker.py (rates the match cameras) when enabled.

For now it only rates and recommends (display); it does not cut. The worker runs in its own
Python environment (ai-venv with torch + ultralytics) so a crash or GPU trouble there never
touches the broadcast. It reports through files in data/ai-director/ (state.json + one
annotated JPEG per camera); this module supervises it (restart with back-off) and serves
the state to the dashboard.

Setup once: scripts/setup-ai-director.sh (creates ai-venv, downloads the two models).
"""
import json
import logging
import math
import subprocess
import threading
import time
from pathlib import Path

import camera_control
import director_scoring
import follow_experiment
import follow_rating
import aligned_frames
import play_state
import media_engine
import pitch_map

log = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent
VENV_PYTHON = BASE / "ai-venv" / "bin" / "python"
WORKER = BASE / "ai_director_worker.py"
MODELS = BASE / "models"
MODEL_FILES = ("yolo26s.pt", "box2boxcam-ball-v1.0.pt")
OUT = BASE / "data" / "ai-director"
SETTINGS = BASE / "data" / "ai-director.json"
FENCES = BASE / "data" / "ai-director-fences.json"   # all fences the operator drew
FENCE_MAX_POINTS = 16
PITCH = BASE / "data" / "ai-director-pitch.json"     # pitch size + all pitch maps
SNAPSHOT_W, SNAPSHOT_H = 1280, 720                  # same framing as the worker's analysis frames
FPS_CHOICES = (2, 5, 10, 15, 20)
STALE_S = 6.0            # worker state older than this = not running
RESTART_MAX_S = 60.0

_lock = threading.Lock()
_settings = {"enabled": False, "fps": 5, "suggest": False}
_proc = None
_supervisor = None
_stop = threading.Event()
_last_error = ""
_restarts = 0
_fences = {}
_pitch = {"pitch": dict(pitch_map.DEFAULT_PITCH), "cams": {}}   # cams: {cam: [{"x", "y", "mark"}]}
# Suggest mode (operator decides): current suggestion, on-air tracking, outcome counts.
_suggester = director_scoring.Suggester()
_suggestion = None
_on_air = {"cam": None, "since": 0.0}
_stats = {"accepted": 0, "ignored": 0, "timed out": 0, "lead lost": 0}


def match_cameras():
    return list(media_engine.MATCH_CAMERAS)


def setup_problem():
    """None when the AI environment is ready, else what is missing."""
    if not VENV_PYTHON.exists():
        return "AI environment missing: run scripts/setup-ai-director.sh"
    missing = [m for m in MODEL_FILES if not (MODELS / m).exists()]
    if missing:
        return "Model files missing (" + ", ".join(missing) + "): run scripts/setup-ai-director.sh"
    return None


def load_settings():
    try:
        data = json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        data = {}
    with _lock:
        if isinstance(data.get("enabled"), bool):
            _settings["enabled"] = data["enabled"]
        if data.get("fps") in FPS_CHOICES:
            _settings["fps"] = data["fps"]
        if isinstance(data.get("suggest"), bool):
            _settings["suggest"] = data["suggest"]
    return dict(_settings)


def _save_settings():
    SETTINGS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(_settings))
    tmp.replace(SETTINGS)


def configure(enabled=None, fps=None, suggest=None):
    """Switch on/off, set the analysis rate (frames per second per camera) and suggest mode."""
    if enabled is not None and type(enabled) is not bool:
        raise ValueError("enabled must be true or false")
    if suggest is not None and type(suggest) is not bool:
        raise ValueError("suggest must be true or false")
    if fps is not None and fps not in FPS_CHOICES:
        raise ValueError(f"fps must be one of {FPS_CHOICES}")
    if enabled and setup_problem():
        raise ValueError(setup_problem())
    with _lock:
        restart = fps is not None and fps != _settings["fps"]
        if enabled is not None:
            _settings["enabled"] = enabled
        if fps is not None:
            _settings["fps"] = fps
        if suggest is not None:
            _settings["suggest"] = suggest
        _save_settings()
        want = _settings["enabled"]
    if restart or not want or suggest is False:
        media_engine.disarm("AI Director settings changed")
    if want:
        if restart:
            _stop_worker()
        start()
    else:
        stop()
    return status()


def _command():
    return [str(VENV_PYTHON), str(WORKER), "--cams", ",".join(match_cameras()),
            "--aligned", str(aligned_frames.path()), "--fps", str(_settings["fps"]), "--out", str(OUT), "--models", str(MODELS),
            "--fences", str(OUT / "fences.json"), "--pitch", str(OUT / "pitch.json")]


# --- Field fences ----------------------------------------------------------------------
# A polygon around the pitch per match camera (relative 0..1 coordinates of the analysis
# frame). Only fixed cameras use it: on a gimbal or in the hand the picture moves.

def load_fences():
    try:
        data = json.loads(FENCES.read_text())
    except (OSError, ValueError):
        data = {}
    clean = {}
    for cam, pts in (data.items() if isinstance(data, dict) else []):
        try:
            clean[cam] = _clean_points(pts)
        except ValueError:
            pass
    with _lock:
        _fences.clear()
        _fences.update({c: p for c, p in clean.items() if c in match_cameras() and p})
    return dict(_fences)


def _clean_points(points):
    if not isinstance(points, list) or (points and not 3 <= len(points) <= FENCE_MAX_POINTS):
        raise ValueError(f"A field fence needs 3 to {FENCE_MAX_POINTS} points (or none to remove it)")
    clean = []
    for pt in points:
        if not (isinstance(pt, (list, tuple)) and len(pt) == 2 and all(
                type(v) in (int, float) and math.isfinite(v) and -0.05 <= v <= 1.05 for v in pt)):
            raise ValueError("Points must be [x, y] between 0 and 1")
        clean.append([round(min(max(float(pt[0]), 0.0), 1.0), 4), round(min(max(float(pt[1]), 0.0), 1.0), 4)])
    return clean


def set_fence(cam, points):
    """Store (or with [] remove) the field fence of one match camera."""
    if cam not in match_cameras():
        raise ValueError("Field fences are for match cameras (Cam 1-4)")
    clean = _clean_points(points)
    with _lock:
        if clean:
            _fences[cam] = clean
        else:
            _fences.pop(cam, None)
        FENCES.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = FENCES.with_suffix(".tmp")
        tmp.write_text(json.dumps(_fences))
        tmp.replace(FENCES)
    sync_fences()
    return clean


def _mounts():
    try:
        return {c["id"]: c.get("mount", "fixed") for c in media_engine.get_cameras()}
    except Exception:  # camera settings unreadable: assume fixed
        return {}


def effective_fences():
    """The fences the worker uses: fixed cameras only."""
    mounts = _mounts()
    with _lock:
        return {c: p for c, p in _fences.items() if mounts.get(c, "fixed") == "fixed"}


def sync_fences():
    """Write the worker's fence and pitch map files when they differ (edited, or a camera's
    mount changed)."""
    _write_if_changed(OUT / "fences.json", json.dumps(effective_fences(), sort_keys=True))
    _write_if_changed(OUT / "pitch.json", json.dumps(effective_pitch(), sort_keys=True))


def _write_if_changed(path, text):
    try:
        if path.read_text() == text:
            return
    except OSError:
        pass
    OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(path)


# --- Pitch maps ------------------------------------------------------------------------
# Per fixed match camera: four or more pitch markings clicked on a still -> a mapping between
# the picture and metres on the pitch (pitch_map.py). Like fences, only fixed cameras use it.

def load_pitch():
    try:
        data = json.loads(PITCH.read_text())
    except (OSError, ValueError):
        data = {}
    try:
        pitch = pitch_map.clean_pitch(data.get("pitch") or {})
    except (ValueError, AttributeError):
        pitch = dict(pitch_map.DEFAULT_PITCH)
    cams = {}
    for cam, points in ((data.get("cams") or {}).items() if isinstance(data, dict) else []):
        try:
            if cam in match_cameras():
                cams[cam] = _clean_pitch_points(points, pitch)
        except ValueError:
            pass
    with _lock:
        _pitch["pitch"], _pitch["cams"] = pitch, {c: p for c, p in cams.items() if p}
    return pitch_state()


def _clean_pitch_points(points, pitch):
    if not isinstance(points, list) or len(points) > pitch_map.MAX_POINTS:
        raise ValueError(f"At most {pitch_map.MAX_POINTS} points")
    marks = pitch_map.landmarks(pitch)
    clean, seen = [], set()
    for pt in points:
        if not isinstance(pt, dict) or pt.get("mark") not in marks:
            raise ValueError("Every point needs a known pitch marking")
        if pt["mark"] in seen:
            raise ValueError(f"{marks[pt['mark']][0]} is used twice")
        seen.add(pt["mark"])
        x, y = pt.get("x"), pt.get("y")
        if not all(type(v) in (int, float) and math.isfinite(v) and -0.05 <= v <= 1.05 for v in (x, y)):
            raise ValueError("Points must be between 0 and 1")
        clean.append({"x": round(float(x), 4), "y": round(float(y), 4), "mark": pt["mark"]})
    if clean:
        pitch_map.PitchMap.from_points(clean, pitch)   # raises with a readable message
    return clean


def _save_pitch():
    PITCH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = PITCH.with_suffix(".tmp")
    tmp.write_text(json.dumps(_pitch, indent=1))
    tmp.replace(PITCH)


def preview_pitch_map(cam, points, pitch=None):
    """Fit without saving: error in metres, the pitch lines in the picture, the view area."""
    if cam not in match_cameras():
        raise ValueError("Pitch maps are for match cameras (Cam 1-4)")
    with _lock:
        pitch = pitch_map.clean_pitch(pitch) if pitch is not None else dict(_pitch["pitch"])
    clean = _clean_pitch_points(points, pitch) if len(points or []) >= pitch_map.MIN_POINTS else None
    if not clean:
        return {"ready": False, "need": pitch_map.MIN_POINTS - len(points or [])}
    m, info = pitch_map.PitchMap.from_points(clean, pitch)
    return {"ready": True, **info, "lines": m.lines(), "view": m.view()}


def set_pitch_map(cam, points):
    """Store (or with [] remove) the pitch map of one match camera."""
    if cam not in match_cameras():
        raise ValueError("Pitch maps are for match cameras (Cam 1-4)")
    with _lock:
        pitch = dict(_pitch["pitch"])
    if points and len(points) < pitch_map.MIN_POINTS:
        raise ValueError(f"A pitch map needs at least {pitch_map.MIN_POINTS} points (or none to remove it)")
    clean = _clean_pitch_points(points or [], pitch)
    with _lock:
        if clean:
            _pitch["cams"][cam] = clean
        else:
            _pitch["cams"].pop(cam, None)
        _save_pitch()
        media_engine.disarm("Pitch map changed", production=True)
    sync_fences()
    return clean


def set_pitch_size(data):
    """Pitch length/width and markings (all maps are refitted with them)."""
    pitch = pitch_map.clean_pitch(data)
    with _lock:
        for cam, points in _pitch["cams"].items():
            try:
                pitch_map.PitchMap.from_points(points, pitch)
            except ValueError as exc:
                raise ValueError(f"{cam}: {exc}")
        _pitch["pitch"] = pitch
        _save_pitch()
        media_engine.disarm("Pitch map changed", production=True)
    sync_fences()
    return pitch


def pitch_state():
    """Pitch size, markings, the maps with their error and view area (for the dashboard)."""
    mounts = _mounts()
    with _lock:
        pitch = dict(_pitch["pitch"])
        cams = {c: [dict(p) for p in pts] for c, pts in _pitch["cams"].items()}
    maps = {}
    for cam, points in cams.items():
        try:
            m, info = pitch_map.PitchMap.from_points(points, pitch)
            maps[cam] = {"points": points, **info, "view": m.view(),
                         "active": mounts.get(cam, "fixed") == "fixed"}
        except ValueError as exc:
            maps[cam] = {"points": points, "problem": str(exc), "active": False}
    marks = pitch_map.landmarks(pitch)
    return {"size": pitch, "maps": maps,
            "landmarks": [{"key": k, "label": v[0], "x": v[1], "y": v[2]} for k, v in marks.items()],
            "lines": [[[round(x, 2), round(y, 2)] for x, y in line] for line in pitch_map.pitch_lines(pitch)]}


def effective_pitch():
    """What the worker uses: pitch size + maps of fixed cameras."""
    mounts = _mounts()
    with _lock:
        return {"pitch": dict(_pitch["pitch"]),
                "cams": {c: p for c, p in _pitch["cams"].items() if mounts.get(c, "fixed") == "fixed"}}


def snapshot(cam):
    """A fresh still of one match camera in the worker's framing (for drawing the fence)."""
    if cam not in match_cameras():
        raise ValueError("Unknown match camera")
    OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = OUT / f"{cam}-still.jpg"
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp",
           "-timeout", "5000000", "-i", f"rtsp://127.0.0.1:8554/{cam}", "-an", "-frames:v", "1",
           "-vf", f"scale={SNAPSHOT_W}:{SNAPSHOT_H}:force_original_aspect_ratio=decrease,"
                  f"pad={SNAPSHOT_W}:{SNAPSHOT_H}:(ow-iw)/2:(oh-ih)/2", "-q:v", "4", "-y", str(path)]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=12)
    except subprocess.TimeoutExpired:
        raise ValueError("The camera did not deliver a picture in time")
    if result.returncode != 0 or not path.is_file():
        raise ValueError("Camera is not publishing")
    return path


def _start_worker():
    global _proc
    OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    _proc = media_engine.Process(_command(), cwd=str(BASE))
    log.info("AI Director started (%s fps per camera)", _settings["fps"])


def _stop_worker():
    global _proc
    proc, _proc = _proc, None
    if proc:
        media_engine._kill_process(proc, "AI Director")


def _supervise():
    """Keep the worker running while enabled; restart it with back-off after a crash."""
    global _last_error, _restarts
    delay = 2.0
    while not _stop.is_set():
        with _lock:
            enabled = _settings["enabled"]
            proc = _proc
        if not enabled:
            break
        if proc is None or proc.poll() is not None:
            media_engine.disarm("AI analysis stopped", production=True)
            if proc is not None:
                _last_error = (proc.error or f"worker exited with code {proc.poll()}").strip()[-400:]
                _restarts += 1
                log.warning("AI Director stopped (%s); restarting in %.0f s", _last_error[-120:], delay)
                if _stop.wait(delay):
                    break
                delay = min(delay * 2, RESTART_MAX_S)
            with _lock:
                if not _settings["enabled"]:
                    break
                try:
                    _start_worker()
                except Exception as exc:  # never let the supervisor thread die
                    _last_error = str(exc)
        elif _state_age() < STALE_S:
            delay = 2.0  # running fine: next crash restarts quickly again
        try:
            sync_fences()  # a camera switched to/from "fixed" mount
        except Exception:
            log.exception("Cannot sync the field fences")
        try:
            _update_suggestion(direct=True)
            _rate_followers()
        except Exception:  # a status hiccup must never stop the supervisor
            media_engine.disarm("AI Director error, see the server log")
            log.exception("AI Director suggestion failed")
        _stop.wait(1.0)


def _rate_followers(now=None):
    """Once a second: the rating of each Touchline camera's picture feeds its follow rating."""
    if _state_age() >= STALE_S:
        return
    cams = _read_state().get("cams", {})
    for cam, report in camera_control.get_reports().items():
        if cam not in cams or not camera_control.is_iphone_app(report.get("app")):
            continue
        following = (report.get("control") or {}).get("tracking") is True
        follow_rating.add(cam, cams[cam], following, now)
        follow_rating.log_row(cam, report.get("tuning_active"), now)
        follow_experiment.add(cam, cams[cam], report, now)


# --- Suggest mode ----------------------------------------------------------------------

SUGGEST_LOG = "suggestions.csv"


def _ready_scores(state):
    """A fresh worker heartbeat alone cannot establish that an individual reader is advancing."""
    readiness = media_engine.camera_readiness()
    now = time.time()
    return {c: v["score"] for c, v in state.get("cams", {}).items()
            if readiness.get(c, {}).get("eligible") and v.get("online")
            and not (v.get("quality") or {}).get("frozen")
            and isinstance(v.get("score"), (int, float))
            and isinstance(v.get("frame_t"), (int, float)) and 0 <= now - v["frame_t"] < 2.5}


def _verified_views(state, ready):
    if state.get("geometry") != pitch_map.revision(effective_pitch()):
        return set()
    return {c for c in ready if state["cams"][c].get("mapped")
            and state["cams"][c].get("map_error") is not None
            and state["cams"][c]["map_error"] <= 3}


def arm():
    global _suggestion
    if not (_settings["enabled"] and _settings["suggest"] and _proc and _proc.poll() is None):
        raise ValueError("Enable AI analysis and Suggest first")
    state = _read_state()
    if media_engine.production_status().get("mode") == "fast":
        media_engine.arm_fast()
    else:
        mapped = _verified_views(state, _ready_scores(state))
        media_engine.arm_director(state.get("aligned"), mapped)
    with _lock:
        _suggester.candidate = None
        _suggester.current = None
        _suggestion = None


def _update_suggestion(now=None, direct=False):
    """Once a second: what is on air, and is another match camera clearly better?"""
    global _suggestion
    now = time.time() if now is None else now
    stream = media_engine.get_stream_status()
    on_air = stream.get("active_camera") or stream.get("selected_camera")
    eligible = media_engine.director_cameras()
    state = _read_state()
    scores = _ready_scores(state)
    group = state.get("aligned")
    production = media_engine.production_status()
    armed = production["armed"]
    # The fast program cuts between moving cameras: no pitch maps, picture scores only.
    fast = production.get("mode") == "fast"
    if group and (not 0 <= time.monotonic() - group["mono"] < .75 or
                  (not fast and state.get("geometry") != pitch_map.revision(effective_pitch()))):
        scores = {}
    if armed:
        approved = media_engine.auto_angles(group)
        if fast:
            pass  # nothing approved right now: Auto waits (see media_engine._fast_angles)
        elif not approved or not approved <= _verified_views(state, scores) or not _proc or _proc.poll() is not None:
            media_engine.disarm("Check analysis freshness, pitch maps and frozen views")
            approved = set()
        scores = {c: s for c, s in scores.items() if c in approved}
    scores, reasons = play_state.rank(scores, state, media_engine.shot_settings(), _pitch['pitch'], armed, plain=fast)
    with _lock:
        if on_air != _on_air["cam"]:
            _on_air.update(cam=on_air, since=now)
        if not _settings["suggest"] or not _settings["enabled"] or _state_age() >= STALE_S:
            if _settings["suggest"] and _settings["enabled"]:
                media_engine.disarm("AI analysis stopped", production=True)
            else:
                media_engine.disarm("AI Director or Suggest is off")
            _suggester.candidate = None
            if _suggester.current:
                _log_finished(now, [_suggester._finish(now, "lead lost")])
            _suggestion = None
            return None
        # The operator is composing: replay, a reporting camera on air, or a PiP / split layout.
        blocked = bool((stream.get("replay") or {}).get("active") or (on_air and on_air not in eligible)
                       or (stream.get("layout") or {}).get("mode", "single") != "single")
        blocked |= bool(production["attached"] and production["hold_s"] > 0)
        _suggestion, finished = _suggester.update(now, scores, on_air, _on_air["since"], blocked)
        _log_finished(now, finished)
        item = _suggestion
        if item:
            item.update(reason=reasons.get(item["cam"], "Picture and action score"),
                        tick=group.get("tick") if group else None,
                        expires=item["since"] + _suggester.SHOW_MAX_S)
    outcome = None
    if direct and armed and item and group and item["on_air"] == on_air:
        ok, message = media_engine.director_take(item["cam"], group)
        outcome = {"taken": ok, "message": message}
    if direct and group:
        media_engine.log_director(dict(tick=group["tick"], session=group["session"], fps=30,
            age_ms=round((time.monotonic()-group["mono"])*1000), geometry=state.get("geometry"),
            scores=scores, reasons=reasons, play=state.get("play"), armed=armed, blocked=blocked,
            on_air=on_air, suggestion=item, outcome=outcome, error_ms=production.get("error_ms")))
    return item


def _log_finished(now, finished):
    for done, outcome in finished:
        _stats[outcome] = _stats.get(outcome, 0) + 1
        try:
            path = OUT / SUGGEST_LOG
            new = not path.exists()
            with path.open("a") as f:
                if new:
                    f.write("time,suggested,score,on_air,on_air_score,shown_s,outcome\n")
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(done['since']))},{done['cam']},"
                        f"{done['score']},{done['on_air'] or ''},{done['on_air_score']},{done['shown_s']},{outcome}\n")
        except OSError:
            pass


def suggestion():
    """The current suggestion for the dashboard (None when off or nothing to suggest)."""
    with _lock:
        item = dict(_suggestion) if _suggestion and _settings["enabled"] and _settings["suggest"] else None
    if not item or item.get("expires", float("inf")) <= time.time():
        return None
    state = _read_state()
    if item.get("tick") is not None and (not live_play(state) or media_engine.production_status()["hold_s"]):
        return None
    return item if item["cam"] in _ready_scores(state) else None


def ignore_suggestion():
    """The operator dismissed it: that camera rests for a while."""
    global _suggestion
    media_engine.disarm("Suggestion ignored")
    with _lock:
        done = _suggester.ignore(time.time())
        _suggestion = None
        if done:
            _log_finished(time.time(), [done])
    return done is not None


def start():
    global _supervisor
    problem = setup_problem()
    if problem:
        raise ValueError(problem)
    with _lock:
        if _supervisor and _supervisor.is_alive():
            return
        _stop.clear()
        _supervisor = threading.Thread(target=_supervise, daemon=True, name="ai-director")
        _supervisor.start()


def stop():
    global _supervisor, _suggestion
    media_engine.disarm("AI Director is off")
    _stop.set()
    if _supervisor:
        _supervisor.join(timeout=3)
        _supervisor = None
    with _lock:
        _suggester.current = _suggester.candidate = _suggestion = None
        _stop_worker()


def autostart():
    """At app start: run if it was enabled last time (and the environment is ready)."""
    load_settings()
    load_fences()
    load_pitch()
    try:
        sync_fences()
    except OSError:
        pass
    if _settings["enabled"] and not setup_problem():
        try:
            start()
        except ValueError as exc:
            log.warning("AI Director not started: %s", exc)


def _read_state():
    try:
        return json.loads((OUT / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def _state_age():
    state = _read_state()
    updated = state.get("updated")
    return time.time() - updated if isinstance(updated, (int, float)) else 1e9


def live_play(state=None):
    if not _settings["enabled"]:
        return None
    if state is None:
        state = _read_state()
    meta = state.get("aligned") or {}
    engine = media_engine.sync_monitor.switcher
    if (engine and not engine.done.is_set() and meta.get("session") == engine.session
            and 0 <= time.monotonic() - meta.get("mono", -1e9) < .75):
        return state.get("play")
    return None


def status():
    state = _read_state()
    updated = state.get("updated")
    age = time.time() - updated if isinstance(updated, (int, float)) else None
    with _lock:
        enabled = _settings["enabled"]
        fps = _settings["fps"]
        running = bool(_proc and _proc.poll() is None)
    fresh = running and age is not None and age < STALE_S
    recommended = state.get("recommended")
    phase = state.get("phase") if fresh else ("starting" if running else ("crashed" if enabled and _last_error else "off"))
    return {
        "enabled": enabled, "fps": fps, "fps_choices": list(FPS_CHOICES), "phase": phase,
        "setup_problem": setup_problem(), "gpu": state.get("gpu") if fresh else None,
        "engine": state.get("engine") if fresh else None,
        "busy": state.get("busy") if fresh else None, "recommended": recommended if fresh and recommended in _ready_scores(state) else None,
        "play": live_play(state) if fresh else None,
        "production": media_engine.production_status(),
        "cameras": match_cameras(), "cams": state.get("cams", {}) if fresh else {},
        "error": _last_error if enabled else "", "restarts": _restarts,
        "fences": dict(_fences), "mounts": _mounts(),
        "pitch": {**pitch_state(), "live": state.get("pitch") if fresh else None},
        "suggest": _settings["suggest"], "suggestion": suggestion(), "suggest_stats": dict(_stats),
    }


def image_path(cam):
    if cam not in match_cameras():
        return None
    path = OUT / f"{cam}.jpg"
    return path if path.is_file() else None
