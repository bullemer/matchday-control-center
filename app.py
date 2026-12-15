#!/usr/bin/env python3
"""
Matchday Live Control Center — Main Flask Server & REST API

Provides endpoints for:
  - Network management (USB tether, Wi-Fi hotspot)
  - MediaMTX / camera status
  - YouTube live stream start/stop
  - Seamless camera switching
  - Audio source selection
  - Live football scoreboard & match clock

Run: python app.py
"""

import logging
import math
import os
import re
import tempfile
import threading
import time
from functools import wraps

from flask import Flask, Response, jsonify, render_template, request, send_file
import recordings
import camera_control
import camera_identity
import follow_experiment
import follow_rating
import media_engine
import falcon_cameras
import falcon_setup
import settings_store
import ai_director
import tactical_service
import tactical_history
import discovery

from browser_overlay import BrowserOverlay, normalize_url

browser_overlay = BrowserOverlay()

import atexit
import json
import secrets
import subprocess
import signal
from pathlib import Path
from urllib.parse import quote, urlsplit
from werkzeug.exceptions import HTTPException
from network_manager import (get_network_status, router_advice, set_router_internet, connect_usb, start_hotspot, get_hotspot_config,
                             stop_hotspot, get_usb_audio_devices, get_audio_outputs, get_firewall_status,
                             UPLINK_CONFLICT)
from media_engine import (ensure_mediamtx, start_mediamtx, get_camera_status, CAMERA_USER, camera_password,
                          get_mediamtx_running, get_stream_status, start_stream, stop_stream,
                          make_target, DESTINATIONS, PROFILES, switch_camera, set_audio_source, shutdown_all,
                          get_audio_levels, set_mic_devices, get_mixer, set_mix, set_follow, set_mute,
                          SUPERSEDED, set_layout, CAMERA_IDS, start_recording, stop_recording,
                          get_recording_status, play_replay, stop_replay, get_replay_status,
                          add_replay_listener, REPLAY_MARGIN, set_hardware_encoding, load_encoder_setting,
                          resume_state, resume, set_mic_delay, load_audio_setting, set_gate, set_monitor,
                          start_monitor_worker, get_cameras, set_camera_info, load_camera_setting,
                          REPORT_CAMERAS, get_camera_inputs, QUALITY_LABELS, set_iso_match,
                          load_recording_setting, nvenc_available, generate_mediamtx_config, quality_for,
                          SRT_LATENCY_MIN, SRT_LATENCY_MAX)

def init_mediamtx():
    if not ensure_mediamtx():
        raise RuntimeError("MediaMTX installation failed; check prerequisites and logs")
    with _init_lock:
        if not _workers_stop.is_set() and not start_mediamtx():
            raise RuntimeError("MediaMTX could not start; check prerequisites and logs")

def get_mediamtx_status():
    return {"running": get_mediamtx_running()}

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("app")

# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------
app = Flask(__name__)

app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
app.config["OPERATOR_PASSWORD"] = os.environ.get("MCC_OPERATOR_PASSWORD")
app.config["OPERATOR_USER"] = os.environ.get("MCC_OPERATOR_USER", "operator")

@app.before_request
def protect_controls():
    if (
        request.path.startswith("/static/")
        or request.path.startswith("/tally/")
        or request.path.startswith("/api/tally/")
        or request.path.startswith("/api/camera-report/")  # phones; checked in the route
    ):
        return None
    password = app.config.get("OPERATOR_PASSWORD")
    auth = request.authorization
    if not password:
        return jsonify(ok=False, error="Operator password has not been configured"), 503
    user_ok = secrets.compare_digest((auth.username or "").encode(), app.config["OPERATOR_USER"].encode()) if auth else False
    if not auth or not user_ok or not secrets.compare_digest((auth.password or "").encode(), password.encode()):
        return jsonify(ok=False, error="Operator login required"), 401, {
            "WWW-Authenticate": 'Basic realm="Matchday operator"', "Cache-Control": "no-store"}
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin and origin != request.host_url.rstrip("/"):
            return jsonify(ok=False, error="Cross-origin control requests are forbidden"), 403
        if not request.is_json or not isinstance(request.get_json(silent=True), dict):
            return jsonify(ok=False, error="A JSON object is required"), 400

@app.after_request
def secure_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response

@app.errorhandler(HTTPException)
def http_error(error):
    return jsonify(ok=False, error=error.description), error.code

# ---------------------------------------------------------------------------
# Scoreboard & match clock state  (server-side, thread-safe)
# ---------------------------------------------------------------------------
SCOREBOARD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SCOREBOARD_PATH = os.path.join(SCOREBOARD_DIR, "scoreboard.txt")

_scoreboard_lock = threading.RLock()
DEFAULT_TEAM_NAMES = {"home_name": "Home", "away_name": "Guest"}  # until the Settings tab says otherwise


def default_team_name(field):
    """Default team names from the Settings tab (Home / Guest unless changed)."""
    return settings_store.get(field) or DEFAULT_TEAM_NAMES[field]
_scoreboard = {
    "home_name": DEFAULT_TEAM_NAMES["home_name"],
    "home_score": 0,
    "away_name": DEFAULT_TEAM_NAMES["away_name"],
    "away_score": 0,
    "visible": True,
    "source": "builtin",
    "overlay_url": "",
}

_clock_lock = _scoreboard_lock
_clock = {
    "running": False,
    "elapsed": 0.0,        # seconds elapsed when last paused / updated
    "start_ts": None,      # time.monotonic() when clock was started
    "half": 1,
    "half_length": 45,     # minutes; the 2nd half starts at this clock time
    "added": 0,            # announced added time of the current half (minutes, 0 = none)
}


def _clock_elapsed():
    """Return current elapsed seconds (accounts for running state)."""
    if _clock["running"] and _clock["start_ts"] is not None:
        return _clock["elapsed"] + (time.monotonic() - _clock["start_ts"])
    return _clock["elapsed"]


def _format_clock(total_seconds):
    """Format elapsed seconds as MM:SS."""
    total_seconds = max(0, int(total_seconds))
    minutes = total_seconds // 60
    seconds = total_seconds % 60
    return f"{minutes:02d}:{seconds:02d}"


def _match_clock_text(elapsed, half, half_length, added=0):
    """Broadcast clock: 32:10; past the end of a half the clock stops at it and the
    stoppage time counts on, as on TV: "45:00 +1:23", with announced added time "(+3)"."""
    end = half_length * 60 * (2 if half == 2 else 1)
    text = _format_clock(elapsed)
    if elapsed >= end + 1:
        over = int(elapsed) - end
        text = f"{_format_clock(end)} +{over // 60}:{over % 60:02d}"
    return text + (f" (+{added})" if added else "")


def _write_scoreboard_file():
    with _scoreboard_lock:
        _write_scoreboard_locked()

def _write_scoreboard_locked():
    """Atomically write scoreboard.txt so FFmpeg drawtext reload=1 never reads a partial file."""
    with _scoreboard_lock:
        home = _scoreboard["home_name"]
        hs = _scoreboard["home_score"]
        away = _scoreboard["away_name"]
        aws = _scoreboard["away_score"]
    with _clock_lock:
        clock_str = _match_clock_text(_clock_elapsed(), _clock["half"], _clock["half_length"], _clock["added"])

    # Only live relays draw this file: a replay shows the recording's own scoreboard, and
    # the live one returns together with the live picture.
    shown = _scoreboard["visible"] and _scoreboard["source"] == "builtin"
    text = f" {home}  {hs} - {aws}  {away}   |   {clock_str} " if shown else ""

    try:
        if Path(SCOREBOARD_PATH).read_text() == text:
            return
    except FileNotFoundError:
        pass
    os.makedirs(SCOREBOARD_DIR, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=SCOREBOARD_DIR, suffix=".tmp", text=True)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp_path, SCOREBOARD_PATH)
    except Exception:
        # Clean up temp file on error
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _get_scoreboard_state():
    """Return combined scoreboard + clock state as a dict."""
    with _scoreboard_lock:
        sb = dict(_scoreboard)
    with _clock_lock:
        elapsed = _clock_elapsed()
        sb["clock"] = _format_clock(elapsed)
        sb["clock_running"] = _clock["running"]
        sb["clock_elapsed_secs"] = round(elapsed, 1)
        sb["half"] = _clock["half"]
        sb["half_length"] = _clock["half_length"]
        sb["added"] = _clock["added"]
        sb["clock_text"] = _match_clock_text(elapsed, _clock["half"], _clock["half_length"], _clock["added"])
    sb["overlay_status"] = browser_overlay.status()
    return sb

# ---------------------------------------------------------------------------
# Helper: wrap endpoint in try/except → always return JSON
# ---------------------------------------------------------------------------

def api_endpoint(f):
    """Decorator that catches exceptions and returns a JSON error response."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        try:
            return f(*args, **kwargs)
        except camera_identity.Conflict as exc:
            return jsonify(ok=False, error=str(exc)), 409
        except (ValueError, TypeError) as exc:
            return jsonify(ok=False, error=str(exc)), 400
        except Exception as exc:
            log.exception("Unhandled error in %s", f.__name__)
            return jsonify({"ok": False, "error": "Operation failed; inspect server logs"}), 500
    return wrapper

# ===================================================================
#  ROUTES
# ===================================================================

# --- UI ---------------------------------------------------------------

def _camera_query():
    password = camera_password()
    return f"?user={CAMERA_USER}&pass={quote(password, safe='')}" if password else ""


@app.route("/")
def index():
    """Serve the main dashboard UI."""
    host = urlsplit(request.host_url).hostname or "localhost"
    if ":" in host:
        host = f"[{host}]"
    destinations = [(name, label, default()) for name, (label, default, _) in DESTINATIONS.items()]
    bitrates = {name: int(video[:-1]) + 128 for name, (_, _, video, _) in PROFILES.items()}
    return render_template("index.html", media_host=host, destinations=destinations, bitrates=bitrates,
                           camera_query=_camera_query(), cameras=get_cameras(),
                           qualities=list(QUALITY_LABELS.items()), default_profile=settings_store.get("profile"),
                           falcon_options=falcon_cameras.options())


@app.route("/tally/<cam_id>")
def tally_page(cam_id):
    """Mobile operator tally screen."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    host = urlsplit(request.host_url).hostname or "localhost"
    if ":" in host:
        host = f"[{host}]"
    cam = next(c for c in get_cameras() if c["id"] == cam_id)
    r = cam["recommended"]
    recommended = (f"{r['size']} · {r['fps']} fps · {r['kbps'] / 1000:g} Mbit/s · keyframe {r['keyframe_s']} s · "
                   + ("H.264 or H.265" if cam["protocol"] == "srt" else "H.264"))
    if cam["protocol"] == "srt":
        # Never the stream id with the camera password: this page needs no login.
        stream_url = (f"srt://{host}:{cam['srt_port']}?streamid={quote('publish:' + cam_id, safe='')}"
                      f"&latency={cam['latency_ms'] * 1000}")
    else:
        stream_url = f"rtmp://{host}:1935/{cam_id}"
    # The tally page needs no login: never show a link holding a password or passphrase.
    show_url = not camera_password() and not cam["encrypt"]
    return render_template("tally.html", cam_id=cam_id, title=cam["short"], media_host=host, show_url=show_url,
                           protocol=cam["protocol"], stream_url=stream_url, recommended=recommended)


@app.route("/api/camera-report/<cam_id>", methods=["POST"])
@api_endpoint
def api_camera_report(cam_id):
    """Camera-password-authenticated phone reports receive tally, settings, zoom and control commands."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    password = camera_password()
    if password and not secrets.compare_digest(request.headers.get("X-Camera-Password", "").encode(), password.encode()):
        return jsonify(ok=False, error="Camera password required"), 401
    if request.content_length and request.content_length > 4096:
        return jsonify(ok=False, error="Report too large"), 413
    data = request.get_json(silent=True)

    def accept(device):
        camera_identity.check(cam_id, device)
        if isinstance(data.get("settings"), dict):
            apply_phone_settings(cam_id, data["settings"])

    def stored():
        policy = next(c for c in get_cameras() if c["id"] == cam_id).get("shot_policy")
        if policy:
            camera_control.enforce(cam_id, ceiling=policy["max_zoom"] if policy["zoom"] == "limited" else None,
                                   stationary=policy["tracking"] == "stationary")

    answer = camera_control.record_report(cam_id, data, tally=lambda: tally_state(cam_id),
                                          config=lambda: phone_config(cam_id), accept=accept, stored=stored)
    rating = follow_rating.summary(cam_id)
    if rating:
        answer["rating"] = rating   # Touchline: how well its picture kept play, last minute
    return jsonify(ok=True, **answer)


@app.route("/api/camera-report/<cam_id>/still", methods=["POST"])
@api_endpoint
def api_camera_still_upload(cam_id):
    """A Touchline phone's wide analysis picture (JPEG body) for drawing the pitch lines on."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    password = camera_password()
    if password and not secrets.compare_digest(request.headers.get("X-Camera-Password", "").encode(), password.encode()):
        return jsonify(ok=False, error="Camera password required"), 401
    installation = request.headers.get("X-Installation-ID")
    epoch = camera_control.check_upload(cam_id, installation)
    if request.content_length is None or request.content_length > camera_control.STILL_MAX:
        return jsonify(ok=False, error="Picture too large"), 413
    request.max_content_length = camera_control.STILL_MAX  # the app-wide limit is for small JSON
    jpeg = request.get_data()
    camera_control.check_upload(cam_id, installation, epoch=epoch, commit=lambda: camera_control.store_still(
        cam_id, jpeg, heading=request.headers.get("X-Heading-Deg"),
        fov=request.headers.get("X-Fov-Deg"), mount=request.headers.get("X-Pitch-Mount")))
    return jsonify(ok=True)


_RECORDING_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")
RECORDING_MAX = 900 * 1024 * 1024   # one file: a few minutes of the wide lens, or a session log


@app.route("/api/camera-report/<cam_id>/recording", methods=["POST"])
@api_endpoint
def api_camera_recording_upload(cam_id):
    """A Touchline phone hands over one file of its wide-lens recording (or the session log that
    belongs to it). Kept under <recordings>/touchline/<camera>/<session>/ for replays."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    password = camera_password()
    if password and not secrets.compare_digest(request.headers.get("X-Camera-Password", "").encode(), password.encode()):
        return jsonify(ok=False, error="Camera password required"), 401
    installation = request.headers.get("X-Installation-ID")
    epoch = camera_control.check_upload(cam_id, installation)
    session = request.headers.get("X-Recording-Session", "")
    name = request.headers.get("X-Recording-File", "")
    if not _RECORDING_NAME.fullmatch(session) or not _RECORDING_NAME.fullmatch(name) \
            or not name.endswith((".mov", ".jsonl")):
        return jsonify(ok=False, error="Not a valid recording name"), 400
    size = request.content_length
    if size is None or size <= 0 or size > RECORDING_MAX:
        return jsonify(ok=False, error="Recording file too large or empty"), 413
    folder = recordings.RECORDINGS_DIR / "touchline" / cam_id / session
    free = recordings.shutil.disk_usage(recordings.RECORDINGS_DIR if recordings.RECORDINGS_DIR.is_dir()
                                        else recordings.RECORDINGS_DIR.parent).free
    if free < size + 2 * 1024 ** 3:
        return jsonify(ok=False, error="The laptop's recordings disk is nearly full"), 507
    request.max_content_length = RECORDING_MAX  # the app-wide limit is for small JSON
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f".{name}.part"
    written = 0
    try:
        with open(part, "wb") as handle:
            while True:
                chunk = request.stream.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                handle.write(chunk)
        if written != size:
            return jsonify(ok=False, error="The upload broke off"), 400
        camera_control.check_upload(cam_id, installation, epoch=epoch, commit=lambda: os.replace(part, folder / name))
    finally:
        if part.exists():
            part.unlink()
    log.info("Touchline recording %s/%s/%s: %.1f MB", cam_id, session, name, written / 1e6)
    return jsonify(ok=True, bytes=written)


@app.route("/api/cameras/<cam_id>/still")
@api_endpoint
def api_camera_still(cam_id):
    """The newest wide picture of a Touchline phone; heading and picture angle in the headers."""
    still = camera_control.get_still(cam_id) if cam_id in CAMERA_IDS else None
    if not still:
        return jsonify(ok=False, error="This camera has not sent a picture"), 404
    response = Response(still["jpeg"], mimetype="image/jpeg")
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Age-S"] = str(still["age_s"])
    for name, key in (("X-Heading-Deg", "heading"), ("X-Fov-Deg", "fov")):
        if still[key] is not None:
            response.headers[name] = f"{still[key]:.2f}"
    if still.get("mount") is not None:
        response.headers["X-Pitch-Mount"] = str(int(still["mount"]))
    return response


# --- Settings tab -------------------------------------------------------------

def _settings_view():
    s = settings_store.get()
    try:
        free = recordings.free_bytes() / recordings.GB
    except OSError:
        free = None
    return {
        "settings": s,
        "login": {"user": app.config["OPERATOR_USER"],
                  "locked": "MCC_OPERATOR_PASSWORD" in os.environ or "MCC_OPERATOR_USER" in os.environ},
        "camera_password_locked": "MCC_CAMERA_PASSWORD" in os.environ,
        "recordings": {"dir": str(recordings.RECORDINGS_DIR), "default_dir": str(recordings.DEFAULT_DIR),
                       "locked": "MCC_RECORDINGS_DIR" in os.environ, "busy": recordings.storage_busy(),
                       "free_gb": round(free, 1) if free is not None else None},
        "profiles": list(settings_store.PROFILES),
    }


def _apply_match_defaults():
    """Default team names and half length for a new match (before a saved one is restored)."""
    with _scoreboard_lock:
        _scoreboard["home_name"] = default_team_name("home_name")
        _scoreboard["away_name"] = default_team_name("away_name")
        _clock["half_length"] = settings_store.get("half_length")


@app.route("/api/settings")
@api_endpoint
def api_settings():
    return jsonify(ok=True, **_settings_view())


@app.route("/api/settings", methods=["POST"])
@api_endpoint
def api_settings_update():
    with _settings_write_lock:
        return _update_settings()


_settings_write_lock = threading.Lock()


def _update_settings():
    """Change settings: camera_password, home_name, away_name, half_length, profile,
    recordings_dir, min_free_gb (any subset)."""
    data = request.get_json()
    changes = {k: v for k, v in data.items() if k in settings_store.DEFAULTS}
    if not changes:
        raise ValueError("Nothing to change")
    if "camera_password" in changes and "MCC_CAMERA_PASSWORD" in os.environ:
        raise ValueError("The camera password is set by the environment variable MCC_CAMERA_PASSWORD")
    changes = {k: settings_store._check(k, v) for k, v in changes.items()}
    password_changed = "camera_password" in changes and changes["camera_password"] != settings_store.get("camera_password")
    storage = {k: changes[k] for k in ("recordings_dir", "min_free_gb") if k in changes}
    if storage:
        if (get_recording_status() or {}).get("active"):
            raise ValueError("Stop the recording before changing where recordings are stored")
        current = settings_store.get()
        recordings.configure_storage(storage.get("recordings_dir", current["recordings_dir"]),
                                     storage.get("min_free_gb", current["min_free_gb"]),
                                     persist=lambda: settings_store.update(changes))
    else:
        settings_store.update(changes)
    if password_changed and get_mediamtx_running():
        generate_mediamtx_config()  # MediaMTX reloads it: cameras must use the new links
    log.info("Settings changed: %s", ", ".join(sorted(changes)))
    return jsonify(ok=True, **_settings_view())


@app.route("/api/settings/login", methods=["POST"])
@api_endpoint
def api_settings_login():
    """Change the operator login: {"current_password", "user", "new_password"}."""
    if "MCC_OPERATOR_PASSWORD" in os.environ or "MCC_OPERATOR_USER" in os.environ:
        raise ValueError("The login is set by environment variables (MCC_OPERATOR_USER / MCC_OPERATOR_PASSWORD)")
    data = request.get_json()
    current = data.get("current_password")
    if not isinstance(current, str) or not secrets.compare_digest(current.encode(), app.config["OPERATOR_PASSWORD"].encode()):
        return jsonify(ok=False, error="The current password is wrong"), 403
    user = data.get("user", app.config["OPERATOR_USER"])
    new = data.get("new_password")
    if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", user):
        raise ValueError("User name: 1-32 letters, digits, dot, - or _")
    if not isinstance(new, str) or len(new) < 8 or len(new) > 128 or any(ord(c) < 32 for c in new):
        raise ValueError("New password: at least 8 characters")
    for name, value in (("operator-user", user), ("operator-password", new)):
        path = RUNTIME_DIR / name
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(value)
        os.replace(tmp, path)
    app.config["OPERATOR_USER"] = user
    app.config["OPERATOR_PASSWORD"] = new
    log.info("Operator login changed (user %s)", user)
    return jsonify(ok=True, message="Login changed: sign in again with the new password")


@app.route("/api/settings/new-match", methods=["POST"])
@api_endpoint
def api_settings_new_match():
    """Start a new match now: default team names, 0:0, clock 00:00 in the 1st half."""
    if get_stream_status().get("active") or (get_recording_status() or {}).get("active"):
        raise ValueError("Stop the stream and the recording before starting a new match")
    with _scoreboard_lock:
        _scoreboard.update(home_score=0, away_score=0)
        _clock.update(running=False, elapsed=0.0, start_ts=None, half=1, added=0)
    _apply_match_defaults()
    _write_scoreboard_file()
    _save_match()
    return jsonify(ok=True, message="New match: " + f"{_scoreboard['home_name']} 0:0 {_scoreboard['away_name']}")


# --- AI Director ---------------------------------------------------------

analytics = tactical_service.Service()


def _analytics_worker():
    analytics.worker(_workers_stop)


@app.route("/api/tactics", methods=["GET", "POST"])
@api_endpoint
def api_tactics():
    state = analytics.configure(request.get_json()) if request.method == 'POST' else analytics.status()
    return jsonify(ok=True, **state)


@app.route("/api/recordings/<sid>/tactics")
@api_endpoint
def recording_tactics(sid):
    file = tactical_history.path(sid)
    if not file.is_file():
        return jsonify(ok=False, error='No analysis for this recording'), 404
    fmt = request.args.get('format', 'review')
    if fmt == 'csv':
        return Response(tactical_history.export(file), mimetype='text/csv',
                        headers={'Content-Disposition': f'attachment; filename="{sid}-tactics.csv"'})
    if fmt == 'jsonl':
        return send_file(file, as_attachment=True, download_name=f'{sid}-tactics.jsonl', max_age=0)
    if fmt != 'review':
        raise ValueError('Unknown analysis format')
    return jsonify(ok=True, **tactical_history.review(file))


@app.route("/api/director")
@api_endpoint
def api_director_status():
    """Scores of the match cameras (AI Director), worker state and setup problems."""
    return jsonify(ok=True, **ai_director.status())


@app.route("/api/director", methods=["POST"])
@api_endpoint
def api_director_configure():
    """{"enabled": true/false, "fps": 2|5|10|15|20}"""
    data = request.get_json()
    result = ai_director.configure(enabled=data.get("enabled"), fps=data.get("fps"), suggest=data.get("suggest"))
    return jsonify(ok=True, **result)


@app.route("/api/director/suggestion/ignore", methods=["POST"])
@api_endpoint
def api_director_ignore():
    """Dismiss the AI Director's current cut suggestion (that camera rests for a while)."""
    return jsonify(ok=True, ignored=ai_director.ignore_suggestion())


@app.route("/api/director/fence/<cam_id>", methods=["POST"])
@api_endpoint
def api_director_fence(cam_id):
    """Field fence of a match camera: {"points": [[x, y], ...]} relative 0..1; [] removes it."""
    points = ai_director.set_fence(cam_id, request.get_json().get("points"))
    return jsonify(ok=True, points=points)


@app.route("/api/director/pitch/<cam_id>", methods=["POST"])
@api_endpoint
def api_director_pitch_map(cam_id):
    """Pitch map of a fixed match camera: {"points": [{"x", "y", "mark"}, ...]} (relative 0..1,
    mark = pitch marking key, at least 4); [] removes it. {"preview": true} only fits."""
    data = request.get_json()
    if data.get("preview"):
        return jsonify(ok=True, **ai_director.preview_pitch_map(cam_id, data.get("points") or [], data.get("pitch")))
    points = ai_director.set_pitch_map(cam_id, data.get("points"))
    return jsonify(ok=True, points=points, pitch=ai_director.pitch_state())


@app.route("/api/director/pitch-size", methods=["POST"])
@api_endpoint
def api_director_pitch_size():
    """Pitch length/width and markings in metres (missing values: 11-a-side)."""
    ai_director.set_pitch_size(request.get_json())
    return jsonify(ok=True, pitch=ai_director.pitch_state())


@app.route("/api/director/snapshot/<cam_id>")
@api_endpoint
def api_director_snapshot(cam_id):
    """A fresh still of a match camera for drawing its field fence (works while the AI is off)."""
    return send_file(ai_director.snapshot(cam_id), mimetype="image/jpeg", max_age=0)


@app.route("/api/director/image/<cam_id>")
def api_director_image(cam_id):
    """Annotated thumbnail of one match camera (ball and players marked)."""
    path = ai_director.image_path(cam_id)
    if not path:
        return jsonify(ok=False, error="No picture yet"), 404
    return send_file(path, mimetype="image/jpeg", max_age=0)


@app.route("/api/cameras/<cam_id>/zoom", methods=["POST"])
@api_endpoint
def api_camera_zoom(cam_id):
    """Operator zoom for a phone camera: {"zoom": 2.0} | {"step": 1 / -1} | {"wide": true}."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    data = request.get_json()
    policy = next(c["shot_policy"] for c in get_cameras() if c["id"] == cam_id)
    if policy["zoom"] == "locked":
        raise ValueError("Dashboard zoom is locked for this slot")
    limit = {"ceiling": policy["max_zoom"]} if policy["zoom"] == "limited" else {}
    target = camera_control.request_zoom(cam_id, **limit, zoom=data.get("zoom"), step=data.get("step"),
                                         wide=data.get("wide") is True)
    media_engine.disarm("Check framing after zoom")
    return jsonify(ok=True, zoom=target)


@app.route("/api/cameras/<cam_id>/tuning", methods=["GET", "POST"])
@api_endpoint
def api_camera_tuning(cam_id):
    """Tuning numbers for a Touchline phone: POST {"name": number | null, ...} merges."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    if request.method == "POST":
        return jsonify(ok=True, tuning=camera_control.set_tuning(cam_id, request.get_json()))
    return jsonify(ok=True, tuning=camera_control.get_tuning(cam_id))


@app.route("/api/cameras/<cam_id>/experiment", methods=["GET", "POST"])
@api_endpoint
def api_camera_experiment(cam_id):
    """Compare models and settings on a Touchline camera, rated by the AI Director.
    POST {"action": "start", "block_s": 180, "variants": [{"label", "detector"?, "tuning"?}, ...]} or {"action": "stop"}."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    if request.method == "POST":
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or body.get("action") not in ("start", "stop"):
            raise ValueError("action must be start or stop")
        if body["action"] == "stop":
            return jsonify(ok=True, experiment=follow_experiment.stop(cam_id))
        return jsonify(ok=True, experiment=follow_experiment.start(cam_id, body.get("variants"), body.get("block_s")))
    return jsonify(ok=True, experiment=follow_experiment.status(cam_id))


@app.post("/api/cameras/<cam_id>/detector")
@api_endpoint
def api_camera_detector(cam_id):
    """Detection model of a Touchline phone: {"name": "<model>" | "" (built-in) | null (phone's own config)}."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "name" not in body:
        raise ValueError("A model name is required")
    return jsonify(ok=True, detector=camera_control.set_detector(cam_id, body["name"]))


@app.post("/api/cameras/<cam_id>/action")
@api_endpoint
def api_camera_action(cam_id):
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error="Unknown camera"), 404
    if phone_config(cam_id)["mode"] != "gimbal":
        raise ValueError("Select the Tracking (XbotGo, gimbal) mount first")
    body = request.get_json(silent=True)
    if isinstance(body, dict) and body.get("action") == "start_tracking":
        policy = next(c["shot_policy"] for c in get_cameras() if c["id"] == cam_id)
        if policy["tracking"] == "stationary":
            raise ValueError("Tracking is disabled for this fixed shot")
    camera_control.request_action(cam_id, body.get("action") if isinstance(body, dict) else None)
    media_engine.disarm("Check framing after gimbal control")
    return jsonify(ok=True), 202


def _tally(cam_id):
    """Tally of one camera: what its operator needs to know (tally page and phone app)."""
    cameras = get_camera_status()
    stream = get_stream_status()
    publishing = bool(cameras.get(cam_id))
    # Only the camera actually in the program picture counts (not one merely selected while
    # the fallback card is on air), and only while the program goes out (stream or recording).
    active_cam = stream.get("active_camera")
    secondary_cam = stream.get("secondary_camera")
    replay = stream.get("replay", {}).get("active", False)
    # A short uplink drop is still a live broadcast: the operator keeps framing.
    stream_active = bool(stream.get("active") or stream.get("state") in ("live", "reconnecting"))
    going_out = stream_active or bool((stream.get("recording") or {}).get("active"))
    in_program = bool(publishing and active_cam == cam_id and not replay)
    on_air = in_program and going_out
    # During a replay the camera it returns to is seconds from being live again.
    returning = bool(replay and publishing and going_out and stream.get("replay", {}).get("camera") == cam_id)
    selected = in_program and not going_out
    secondary = bool(publishing and secondary_cam == cam_id and going_out)
    return {
        "cam_id": cam_id,
        "name": next(c["label"] for c in get_cameras() if c["id"] == cam_id),
        "role": "report" if cam_id in REPORT_CAMERAS else "match",
        "publishing": publishing,
        "on_air": on_air,
        "selected": selected,
        "secondary": secondary,
        "stream_active": stream_active,
        "stream_state": stream.get("state", "stopped"),
        "replay": replay,
        "returning": returning,
        "replay_hold": bool(replay and stream.get("replay", {}).get("hold")),
    }


APP_MODES = {"fixed": "fixed", "tracking": "gimbal", "handheld": "reporter"}   # Cams tab mount -> app mode


def phone_config(cam_id):
    """What the dashboard's camera settings ask of a Matchday Camera phone (Android): app mode from
    the mount, resolution and bitrate from the quality, SRT latency. (Not the passphrase:
    the report endpoint needs no login.)"""
    cam = next(c for c in get_cameras() if c["id"] == cam_id)
    r = cam["recommended"]
    width, height = (int(v) for v in r["size"].split("x"))
    return {"mode": APP_MODES.get(cam.get("mount"), "fixed"), "width": width, "height": height,
            "kbps": r["kbps"], "fps": r["fps"], "latency_ms": cam["latency_ms"]}


PHONE_MOUNTS = {mode: mount for mount, mode in APP_MODES.items()}


def apply_phone_settings(cam_id, settings):
    """The operator changed mode, resolution or latency in the phone app: the dashboard's
    camera settings follow (last change wins), so the next answer does not change it back."""
    changes = {}
    cam = next(c for c in get_cameras() if c["id"] == cam_id)
    mount = PHONE_MOUNTS.get(settings.get("mode"))
    if mount and mount != cam.get("mount"):
        changes["mount"] = mount
    try:
        quality = quality_for(int(settings["width"]), int(settings["height"]), int(settings["kbps"]))
    except (KeyError, TypeError, ValueError):
        quality = None
    if quality and quality != cam.get("quality"):
        changes["quality"] = quality
    latency = settings.get("latency_ms")
    if type(latency) is int and latency != cam.get("latency_ms"):
        changes["latency_ms"] = max(SRT_LATENCY_MIN, min(SRT_LATENCY_MAX, latency))
    if not changes:
        return
    ok, message = set_camera_info(cam_id, **changes)
    log.info("%s: settings from the phone app %s: %s", cam_id, changes, message if ok else "refused - " + message)


def tally_state(cam_id):
    """One word for the phone app: live | returning | secondary | selected | "" (not in the picture)."""
    t = _tally(cam_id)
    for key, word in (("on_air", "live"), ("returning", "returning"), ("secondary", "secondary"), ("selected", "selected")):
        if t[key]:
            return word
    return ""


@app.route("/api/tally/<cam_id>")
@api_endpoint
def api_tally_status(cam_id):
    """Lightweight tally status for camera operators (no basic auth required)."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    return jsonify(ok=True, **_tally(cam_id))


# --- Combined status (polled by UI every ~2 s) ------------------------

@app.route("/api/production", methods=["POST"])
@api_endpoint
def api_production():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Expected production settings")
    action = data.get("action")
    if action in ("fast_on", "fast_off"):
        media_engine.fast_action(action == "fast_on")
    elif action == "arm":
        ai_director.arm()
    elif action == "disarm":
        media_engine.disarm()
    else:
        media_engine.buffer_action(action, data.get("profile", "720p"), data.get("delay_ms", 750))
    return jsonify(ok=True, production=media_engine.production_status())


@app.route("/api/production/preview/<cam>")
@api_endpoint
def production_preview(cam):
    import aligned_frames
    group = aligned_frames.read(aligned_frames.path())
    if not group or cam not in group[1]:
        return Response(status=404)
    return Response(group[1][cam], mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@app.route("/api/camera-sync", methods=["POST"])
@api_endpoint
def api_camera_sync():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Expected measurement settings")
    monitor = media_engine.sync_monitor
    if monitor.switcher:
        raise ValueError("Stop the aligned buffer before changing the measurement")
    if data.get("action") == "stop":
        monitor.stop()
    elif data.get("action") == "start":
        cameras, reference = data.get("cameras"), data.get("reference")
        if (not isinstance(cameras, list) or not 2 <= len(cameras) <= 4 or
                any(c not in media_engine.MATCH_CAMERAS for c in cameras) or
                len(set(cameras)) != len(cameras) or reference not in cameras):
            raise ValueError("Choose two to four distinct match cameras including the reference")
        monitor.start(cameras, reference)
    else:
        raise ValueError("Unknown measurement action")
    return jsonify(ok=True, sync=monitor.status())


@app.route("/api/status")
@api_endpoint
def api_status():
    """Return combined network + camera + stream + scoreboard status."""
    network = dict(_diagnostics.get("network", {}))
    cameras = get_camera_status()
    mediamtx = get_mediamtx_status()
    stream = get_stream_status()
    scoreboard = _get_scoreboard_state()
    audio_devices = list(_diagnostics.get("audio_devices", []))

    return jsonify({
        "ok": True,
        "network": network,
        "cameras": cameras,
        "camera_list": get_cameras(),
        "storage_busy": recordings.storage_busy(),
        "camera_inputs": get_camera_inputs(),
        "camera_reports": camera_control.get_reports(),
        "camera_bindings": camera_control.bindings(),
        "camera_readiness": media_engine.camera_readiness(),
        "camera_sync": media_engine.sync_monitor.status(),
        "production": {**media_engine.production_status(), "play": ai_director.live_play()},
        "falcons": falcon_cameras.status(),
        "follow_ratings": follow_rating.summaries(),
        "follow_experiments": follow_experiment.statuses(),
        "director_suggestion": ai_director.suggestion(),
        "mediamtx": mediamtx,
        "stream": stream,
        "scoreboard": scoreboard,
        "audio_devices": audio_devices,
        "firewall": _diagnostics.get("firewall", {}),
        "diagnostics_updated_at": _diagnostics.get("updated_at"),
        "initialization_error": _initialization_error,
    })


# --- Network -----------------------------------------------------------

def _network_status(check_internet=True):
    """Network status in the operator's camera-network mode; in router mode with advice.
    The first router address seen is remembered: it is what phones and the Pi were set up
    with, so a later change is reported until the operator confirms it."""
    network = get_network_status(check_internet=check_internet, mode=settings_store.get("network_mode"),
                                 router_iface=settings_store.get("router_iface"))
    if network.get("camera_mode") == "router":
        ip = (network.get("router") or {}).get("ip")
        if ip and not settings_store.get("router_ip"):
            settings_store.update({"router_ip": ip})
    if settings_store.get("network_mode") == "router":
        network["router_advice"] = router_advice(network, settings_store.get("router_ip") or None)
        network["router_known_ip"] = settings_store.get("router_ip") or None
    return network


@app.route("/api/network/mode", methods=["POST"])
@api_endpoint
def api_network_mode():
    """{"mode": "auto"|"router"}: where camera phones connect."""
    mode = (request.get_json(force=True, silent=True) or {}).get("mode")
    changes = {"network_mode": mode}
    if "interface" in request.json:
        changes["router_iface"] = request.json["interface"]
    settings_store.update(changes)
    log.info("Camera network mode: %s", mode)
    _refresh_network()
    return jsonify(ok=True, network=_diagnostics.get("network"))


@app.route("/api/network/router-internet", methods=["POST"])
@api_endpoint
def api_router_internet():
    """{"via": "phone"|"router"}: whether the router link may carry the internet."""
    via = (request.get_json(force=True, silent=True) or {}).get("via")
    ok, message = set_router_internet(_network_status(check_internet=False), via)
    log.info("Router internet via %s: %s", via, message)
    _refresh_network()
    return jsonify(ok=ok, message=message), 200 if ok else 502


@app.route("/api/network/router-confirm-ip", methods=["POST"])
@api_endpoint
def api_router_confirm_ip():
    """The operator updated phones and Pi: the current router address is the new reference."""
    ip = ((_network_status(check_internet=False).get("router") or {}).get("ip")) or ""
    if not ip:
        raise ValueError("Not connected to the router")
    settings_store.update({"router_ip": ip})
    _refresh_network()
    return jsonify(ok=True, message=f"Camera address {ip} confirmed")


@app.route("/api/network/usb-connect", methods=["POST"])
@api_endpoint
def api_usb_connect():
    """Connect the USB tethering interface."""
    log.info("USB connect requested")
    # Auto-detect USB interface from network status
    net = _network_status(check_internet=False)
    iface = net.get("usb_iface")
    if not iface:
        return jsonify({"ok": False, "message": "No USB tethering interface detected"}), 404
    success, msg = connect_usb(iface)
    status_code = 200 if success else 502
    return jsonify({"ok": success, "message": msg}), status_code


@app.route("/api/network/hotspot-start", methods=["POST"])
@api_endpoint
def api_hotspot_start():
    """Start the Wi-Fi hotspot with the given SSID and password."""
    data = request.get_json(force=True, silent=True) or {}
    ssid = data.get("ssid", "MatchdayLive")
    password = data.get("password", "")

    if not isinstance(ssid, str) or not 1 <= len(ssid.encode()) <= 32:
        raise ValueError("SSID must be 1–32 bytes")
    # Empty password: reuse the one saved with the hotspot profile.
    if not isinstance(password, str) or (password and not 8 <= len(password) <= 63):
        return jsonify({"ok": False, "error": "Password must be 8–63 characters"}), 400

    force = data.get("force", False)
    if type(force) is not bool:
        return jsonify({"ok": False, "error": "force must be true or false"}), 400
    log.info("Hotspot start requested: ssid=%s%s", ssid, " (taking over the internet Wi-Fi)" if force else "")
    success, msg = start_hotspot(ssid, password, force=force)
    if msg == UPLINK_CONFLICT:  # the dashboard asks the operator, then retries with force
        return jsonify({"ok": False, "confirm": True, "message": msg}), 409
    _refresh_network()
    status_code = 200 if success else 502
    return jsonify({"ok": success, "message": msg}), status_code


@app.route("/api/network/hotspot-config", methods=["GET"])
@api_endpoint
def api_hotspot_config():
    """Saved hotspot SSID and password, to prefill the dashboard form."""
    return jsonify({"ok": True, **get_hotspot_config()})


def _refresh_network():
    """Update cached network diagnostics now, so the dashboard shows the result of a
    hotspot change on its next poll instead of after the next 5 s probe."""
    try:
        network = _network_status(check_internet=False)
        _diagnostics.update(network=network, firewall=get_firewall_status(network))
    except Exception:
        log.exception("Network refresh failed")


@app.route("/api/network/hotspot-stop", methods=["POST"])
@api_endpoint
def api_hotspot_stop():
    """Stop the Wi-Fi hotspot."""
    log.info("Hotspot stop requested")
    success, msg = stop_hotspot()
    _refresh_network()
    status_code = 200 if success else 502
    return jsonify({"ok": success, "message": msg}), status_code


# --- Stream (YouTube) -------------------------------------------------

@app.route("/api/stream/start", methods=["POST"])
@api_endpoint
def api_stream_start():
    """GO LIVE: {"destinations": {"youtube"|"facebook"|"twitch"|"custom": {"key", "server"?}},
    "profile", "record"}. "stream_key" alone still means YouTube. While live, only the
    destinations that are not running yet are added."""
    data = request.get_json(force=True, silent=True) or {}
    destinations = data.get("destinations")
    if destinations is None and "stream_key" in data:
        destinations = {"youtube": {"key": data["stream_key"]}}
    if not isinstance(destinations, dict) or not destinations:
        return jsonify({"ok": False, "error": "Choose at least one streaming destination"}), 400
    targets = {}
    for name, settings in destinations.items():
        if not isinstance(settings, dict):
            raise ValueError("Each destination needs a key and optional server")
        targets[name] = make_target(name, text_field(settings, "key", 300), text_field(settings, "server", 300) or None)
    record, remember = data.get("record", False), data.get("remember")
    if type(record) is not bool:
        raise ValueError("record must be true or false")
    if remember is not None and type(remember) is not bool:
        raise ValueError("remember must be true or false")
    log.info("Stream start requested (%s, record=%s)", ", ".join(targets), record)
    success, msg = start_stream(targets, text_field(data, "profile", 10, "720p"),
                                record=record, title=_match_title())
    if success and remember:
        _remember_keys({name: settings["key"] for name, settings in destinations.items() if settings.get("key")})
    elif remember is False:
        _forget_keys()
    status_code = 200 if success else 502
    return jsonify({"ok": success, "message": msg}), status_code


# Stream keys are kept on this laptop (data/ is private, owner-only file) so the operator
# does not paste them again every match; only the logged-in dashboard can read them.
def _keys_path():
    return RUNTIME_DIR / "stream-keys.json"


def _stored_keys():
    try:
        keys = json.loads(_keys_path().read_text())
        return {k: v for k, v in keys.items() if isinstance(v, str)} if isinstance(keys, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember_keys(keys):
    if not keys:
        return
    stored = {**_stored_keys(), **keys}
    path = _keys_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")  # created 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(stored, f)
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        log.exception("Cannot save the stream keys")


def _forget_keys():
    _keys_path().unlink(missing_ok=True)


@app.route("/api/stream/keys", methods=["GET"])
@api_endpoint
def api_stream_keys():
    keys = _stored_keys()
    return jsonify({"ok": True, "remembered": bool(keys), "keys": keys})


@app.route("/api/stream/keys/forget", methods=["POST"])
@api_endpoint
def api_stream_keys_forget():
    _forget_keys()
    log.info("Saved stream keys removed")
    return jsonify({"ok": True, "message": "Saved stream keys removed from this laptop"})


@app.route("/api/stream/stop", methods=["POST"])
@api_endpoint
def api_stream_stop():
    """Stop streaming everywhere, or one destination with {"destination": name}."""
    global _resume_pending
    data = request.get_json(force=True, silent=True) or {}
    name = text_field(data, "destination", 20) or None
    log.info("Stream stop requested (%s)", name or "all destinations")
    with _resume_control_lock:
        success, msg = stop_stream(name)
        if _resume_pending is not None:
            targets = _resume_pending.get("targets", {})
            if name is None or name in targets:
                if name is None:
                    targets.clear()
                else:
                    targets.pop(name)
                if not targets and not _resume_pending.get("record"):
                    _resume_pending = None
                success, msg = True, "Stopped streaming"
        if success:
            _save_live_state(include_pending=True)
    status_code = 200 if success else 409 if name else 502
    return jsonify({"ok": success, "message": msg}), status_code


# --- Recording & highlights --------------------------------------------

def _match_title():
    with _scoreboard_lock:
        return f"{_scoreboard['home_name']} vs {_scoreboard['away_name']}"


def _match_moment():
    """Match clock and score for a highlight, e.g. ("23:41", "Home 1-0 Guest")."""
    with _scoreboard_lock:
        sb = dict(_scoreboard)
        clock = _format_clock(_clock_elapsed())
    return clock, f"{sb['home_name']} {sb['home_score']}-{sb['away_score']} {sb['away_name']}"


def _auto_goal_marker(team, delta):
    session = get_recording_status()
    if not session["active"]:
        return
    try:
        if delta > 0:
            clock, score = _match_moment()
            recordings.add_marker(session["session"], "Goal", clock, score, auto=team)
        else:
            recordings.withdraw_auto_goal(session["session"], team)
    except (ValueError, OSError):
        log.exception("Cannot update the goal highlight")


@app.route("/api/recording/start", methods=["POST"])
@api_endpoint
def api_recording_start():
    """Record the finished program (with scoreboard) to this laptop; YouTube optional."""
    data = request.get_json(force=True, silent=True) or {}
    log.info("Recording start requested")
    success, msg = start_recording(text_field(data, "profile", 10, "720p"), title=_match_title())
    return jsonify({"ok": success, "message": msg}), 200 if success else 502


@app.route("/api/recording/stop", methods=["POST"])
@api_endpoint
def api_recording_stop():
    log.info("Recording stop requested")
    success, msg = stop_recording()
    if success:
        _save_live_state()
    return jsonify({"ok": success, "message": msg}), 200 if success else 409


@app.route("/api/markers", methods=["POST"])
@api_endpoint
def api_marker_add():
    """Mark a highlight now on the running recording: {"label": "Highlight"|"Goal"|...}."""
    data = request.get_json(force=True, silent=True) or {}
    session = get_recording_status()
    if not session["active"]:
        return jsonify({"ok": False, "error": "Start recording to mark highlights"}), 409
    clock, score = _match_moment()
    marker = recordings.add_marker(session["session"], text_field(data, "label", 20, "Highlight"), clock, score)
    return jsonify({"ok": True, "message": f"⭐ {marker['label']} marked at {clock}", "marker": marker})


@app.route("/api/recordings", methods=["GET"])
@api_endpoint
def api_recordings():
    status = get_recording_status()
    return jsonify({"ok": True, "recordings": recordings.list_sessions(live_wall=time.time()),
                    "free_bytes": recordings.free_bytes(), "labels": list(recordings.LABELS),
                    "recordable_bytes": recordings.room_left(status["session"] if status["active"] else None),
                    "recording": status})


@app.route("/api/recording/match-cameras", methods=["POST"])
@api_endpoint
def api_iso_match():
    """{"on": bool}: also record every match camera on its own (material for automatic cutting)."""
    data = request.get_json(force=True, silent=True) or {}
    if type(data.get("on")) is not bool:
        raise ValueError("on must be true or false")
    ok, message = set_iso_match(data["on"])
    return jsonify(ok=ok, message=message, recording=get_recording_status())


@app.route("/recordings/<sid>/cuts.csv", methods=["GET"])
def recording_cuts(sid):
    """The session's cut log: what was on air when, chosen by whom."""
    try:
        body = recordings.cuts_csv(sid)
    except ValueError:
        return jsonify({"ok": False, "error": "Unknown recording"}), 404
    return app.response_class(body, mimetype="text/csv",
                              headers={"Content-Disposition": f'attachment; filename="{sid}-cuts.csv"'})


@app.route("/api/recordings/<sid>/markers/<mid>", methods=["POST"])
@api_endpoint
def api_marker_update(sid, mid):
    data = request.get_json(force=True, silent=True) or {}
    if data.get("delete") is True:
        recordings.delete_marker(sid, mid)
        return jsonify({"ok": True, "message": "Highlight removed"})
    marker = recordings.update_marker(sid, mid, text_field(data, "label", 20))
    return jsonify({"ok": True, "message": "Highlight updated", "marker": marker})


@app.route("/api/recordings/<sid>/markers/<mid>/clip", methods=["POST"])
@api_endpoint
def api_marker_clip(sid, mid):
    background = request.json.get("background") is True
    name = recordings.start_export(sid, mid, background=background)
    if background:
        return jsonify(ok=True, message="Exporting clip…"), 202
    return jsonify({"ok": True, "message": "Clip ready", "clip": name})


@app.route("/api/recordings/<sid>/reel", methods=["POST"])
@api_endpoint
def api_recording_reel(sid):
    background = request.json.get("background") is True
    name = recordings.start_export(sid, background=background)
    if background:
        return jsonify(ok=True, message="Building highlight reel…"), 202
    return jsonify({"ok": True, "message": "Highlight reel ready", "file": name})


@app.route("/api/recordings/<sid>/finalize", methods=["POST"])
@api_endpoint
def api_recording_finalize(sid):
    if get_recording_status()["session"] == sid:
        return jsonify({"ok": False, "error": "Stop the recording first"}), 409
    recordings.finalize_async(sid)
    return jsonify({"ok": True, "message": "Saving the recording…"})


@app.route("/api/recordings/<sid>/delete", methods=["POST"])
@api_endpoint
def api_recording_delete(sid):
    if get_recording_status()["session"] == sid:
        return jsonify({"ok": False, "error": "Stop the recording first"}), 409
    recordings.delete_session(sid)
    return jsonify({"ok": True, "message": "Recording deleted"})


@app.route("/recordings/<sid>/<path:name>", methods=["GET"])
def recording_file(sid, name):
    """Recorded files: played in the dashboard, or downloaded with ?download=1."""
    try:
        path = recordings.file_path(sid, name)
    except ValueError:
        return jsonify({"ok": False, "error": "Unknown file"}), 404
    return send_file(path, mimetype="video/mp2t" if path.suffix == ".ts" else "video/mp4",
                     as_attachment=request.args.get("download") == "1",
                     download_name=path.name, conditional=True, max_age=0)


@app.route("/api/replay", methods=["POST"])
@api_endpoint
def api_replay():
    """Instant replay from the running recording: {"seconds": 3-30, "speed": 1|0.5}
    for the last seconds, or {"marker": "<id>"} around a highlight (both return to live
    by themselves), or CAM REPLAY {"start": timeline seconds, "speed", "hold": true},
    on air until a cut to a camera."""
    data = request.get_json(force=True, silent=True) or {}
    seconds, speed, marker = data.get("seconds", 10), data.get("speed", 1), data.get("marker")
    start, hold = data.get("start"), data.get("hold", False)
    if type(seconds) not in (int, float) or type(speed) not in (int, float):
        raise ValueError("seconds and speed must be numbers")
    if start is not None and (type(start) not in (int, float) or not math.isfinite(start) or start < 0):
        raise ValueError("start must be a position in seconds")
    if marker is not None and type(marker) is not str:
        raise ValueError("marker must be a highlight id")
    if type(hold) is not bool:
        raise ValueError("hold must be true or false")
    log.info("Replay requested (seconds=%s, speed=%s, marker=%s, start=%s, hold=%s)", seconds, speed, marker, start, hold)
    success, msg = play_replay(float(seconds), float(speed), marker=marker,
                               start=None if start is None else float(start), hold=hold)
    if not success and msg == SUPERSEDED:
        return jsonify({"ok": True, "message": "Replaced by a newer action"})
    return jsonify({"ok": success, "message": msg}), 200 if success else 409


@app.route("/api/replay/timeline", methods=["GET"])
@api_endpoint
def api_replay_timeline():
    """CAM REPLAY timeline: how much of the running recording can be replayed, and its highlights."""
    session = get_recording_status()
    if not session["active"]:
        return jsonify({"ok": True, "available": False})
    info = recordings.get(session["session"])
    edge = max(0.0, recordings.written_duration(session["session"]) - REPLAY_MARGIN)
    return jsonify({"ok": True, "available": True, "session": session["session"], "edge": round(edge, 1),
                    "markers": [{k: m[k] for k in ("id", "label", "offset", "time", "clock")} for m in info["markers"]]})


@app.route("/api/replay/frame", methods=["GET"])
def api_replay_frame():
    """JPEG still of the running recording at ?t=<timeline seconds> (CAM REPLAY preview)."""
    session = get_recording_status()
    try:
        offset = float(request.args.get("t", ""))
        if not session["active"] or not math.isfinite(offset):
            raise ValueError
        image = recordings.frame_at(session["session"], offset)
    except (ValueError, OSError, subprocess.SubprocessError):
        return jsonify({"ok": False, "error": "No picture at that moment yet"}), 404
    return app.response_class(image, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@app.route("/api/replay/stop", methods=["POST"])
@api_endpoint
def api_replay_stop():
    success, msg = stop_replay()
    return jsonify({"ok": success, "message": msg}), 200 if success else 409


def _replay_changed(active):
    """Hide the Score67 overlay while a replay (with its own scoreboard) is on air. The
    built-in scoreboard needs nothing: replay relays do not draw it."""
    browser_overlay.suspend(active)


add_replay_listener(_replay_changed)


# --- Camera switching --------------------------------------------------

@app.route("/api/switch/<cam_id>", methods=["POST"])
@api_endpoint
def api_switch_camera(cam_id):
    """Operator switch. Only the internal director can present a current Auto permit."""
    if cam_id not in CAMERA_IDS:
        return jsonify({"ok": False, "error": f"Invalid camera id '{cam_id}'. Use one of {CAMERA_IDS}"}), 400
    data = request.get_json(force=True, silent=True) or {}
    source = text_field(data, "source", 10, "manual")
    if source != "manual":
        raise ValueError("Automatic cuts come only from the armed director in this Control Center")

    log.info("Camera switch requested: %s (%s)", cam_id, source)
    success, msg = switch_camera(cam_id, source=source)
    if not success and msg == SUPERSEDED:
        # A newer cut (or STOP) replaced this one; the client follows the latest request.
        return jsonify({"ok": False, "superseded": True, "message": msg}), 409
    status_code = 200 if success else 502
    return jsonify({"ok": success, "message": msg, "active_camera": cam_id}), status_code


@app.route("/api/layout", methods=["POST"])
@api_endpoint
def api_layout():
    data = request.get_json()
    mode = text_field(data, "mode", 10)
    main = text_field(data, "main", 10)
    secondary = text_field(data, "secondary", 10, REPORT_CAMERAS[0])
    position = text_field(data, "position", 20, "top-right")
    if mode not in ("single", "pip", "split") or main not in CAMERA_IDS or secondary not in CAMERA_IDS:
        raise ValueError("Invalid layout or camera")
    if mode != "single" and main == secondary:
        raise ValueError("Choose different main and second cameras")
    if mode != "single" and main not in REPORT_CAMERAS and secondary not in REPORT_CAMERAS:
        raise ValueError("Two pictures need a reporting camera: match cameras are shown one at a time")
    if position not in ("top-left", "top-right", "bottom-left", "bottom-right"):
        raise ValueError("Invalid picture-in-picture position")
    ok, message = set_layout(mode, main, secondary, position)
    return jsonify(ok=ok, message=message, stream=get_stream_status()), 200 if ok else 409 if message == SUPERSEDED else 502


@app.route("/api/cameras/<cam_id>", methods=["POST"])
@api_endpoint
def api_camera_info(cam_id):
    """Camera settings: label (name), position (e.g. "Left goal"), protocol (rtmp/srt),
    latency_ms (SRT delay), encrypt (SRT passphrase on/off), new_passphrase, quality."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    data = request.get_json(force=True, silent=True) or {}
    fields = {}
    if "label" in data:
        fields["label"] = text_field(data, "label", 24)
    if "position" in data:
        fields["position"] = text_field(data, "position", 40)
    if "shot_policy" in data:
        if not isinstance(data["shot_policy"], dict):
            raise ValueError("Expected a shot policy object")
        fields["shot_policy"] = data["shot_policy"]
    for name in ("protocol", "quality", "mount", "shot_role"):
        if name in data:
            fields[name] = text_field(data, name, 10)
    if "latency_ms" in data:
        if type(data["latency_ms"]) is not int:
            raise ValueError("latency_ms must be a whole number of milliseconds")
        fields["latency_ms"] = data["latency_ms"]
    for name in ("encrypt", "new_passphrase", "wide"):
        if name in data:
            if type(data[name]) is not bool:
                raise ValueError(f"{name} must be true or false")
            fields[name] = data[name]
    ok, message = set_camera_info(cam_id, **fields)
    return jsonify(ok=ok, message=message, cameras=get_cameras()), 200 if ok else 400


@app.route("/api/cameras/<cam_id>/binding", methods=["POST"])
@api_endpoint
def api_camera_binding(cam_id):
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error="Unknown camera"), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get("release", False)) is not bool:
        raise ValueError("Expected camera identity and optional release flag")
    camera_control.bind_device(cam_id, data)
    return jsonify(ok=True, bindings=camera_control.bindings())


# --- XbotGo Falcon without a phone -----------------------------------

@app.route("/api/falcon/find")
@api_endpoint
def api_falcon_find():
    """Falcons on this computer's networks: id, address, firmware and the slot that uses each.
    Takes a few seconds (every host with an open MQTT port is asked who it is)."""
    problem = falcon_cameras.options()["problem"]
    if problem:
        return jsonify(ok=False, error=problem), 503
    return jsonify(ok=True, falcons=falcon_cameras.find(fresh=True))


@app.route("/api/cameras/<cam_id>/falcon", methods=["POST"])
@api_endpoint
def api_camera_falcon(cam_id):
    """One of: {"id", "host"?, "quality"?} show this Falcon in the slot; {"remove": true} give
    the slot back to a phone; {"quality": key} stream quality; {"mode": id} sport mode;
    {"record": "start"|"pause"|"resume"|"stop"} recording on the Falcon's SD card;
    {"recenter": true} the gimbal finds its centre again."""
    if cam_id not in CAMERA_IDS:
        return jsonify(ok=False, error=f"Unknown camera '{cam_id}'"), 404
    data = request.get_json(force=True, silent=True) or {}
    if data.get("remove") is True:
        ok, message = falcon_cameras.remove(cam_id)
    elif "id" in data:
        ok, message = camera_control.assign_falcon(cam_id, lambda: falcon_cameras.assign(
            cam_id, text_field(data, "id", 12), host=text_field(data, "host", 64),
            quality=text_field(data, "quality", 12) or None, cameras=CAMERA_IDS))
        if ok and cam_id not in REPORT_CAMERAS:
            set_camera_info(cam_id, mount="tracking")  # a Falcon follows play (matters for automatic cutting)
    elif "quality" in data:
        ok, message = falcon_cameras.set_quality(cam_id, text_field(data, "quality", 12))
    elif "mode" in data:
        if type(data["mode"]) is not int or not 0 < data["mode"] < 1000:
            raise ValueError("mode must be a sport mode number")
        ok, message = falcon_cameras.set_mode(cam_id, data["mode"])
    elif "record" in data:
        ok, message = falcon_cameras.record(cam_id, text_field(data, "record", 8))
    elif data.get("recenter") is True:
        ok, message = falcon_cameras.recenter(cam_id)
    else:
        raise ValueError("Nothing to change")
    return jsonify(ok=ok, message=message, error=None if ok else message, cameras=get_cameras(),
                   falcons=falcon_cameras.status()), 200 if ok else 400


@app.route("/api/falcon/setup", methods=["GET", "POST"])
@api_endpoint
def api_falcon_setup():
    """GET: Falcons that can be put onto a Wi-Fi (reachable on a network, or only their hotspot
    in range) and the dashboard hotspot's name as a suggestion.
    POST {"id", "route": "network"|"hotspot", "host"?, "ssid", "password"}: send that Wi-Fi to
    the Falcon. Takes up to a minute (the Falcon answers after its attempt to join)."""
    problem = falcon_cameras.options()["problem"]
    if problem:
        return jsonify(ok=False, error=problem), 503
    if request.method == "GET":
        hotspot = get_hotspot_config()
        return jsonify(ok=True, falcons=falcon_setup.candidates(),
                       suggestion={"ssid": hotspot["ssid"], "password": hotspot["password"]})
    data = request.get_json(force=True, silent=True) or {}
    fid, ssid = text_field(data, "id", 12), text_field(data, "ssid", 32)
    password = data.get("password", "")
    if not isinstance(password, str) or len(password) > 63:
        raise ValueError("password must be text of at most 63 characters")
    if text_field(data, "route", 10) == "hotspot":
        ok, message = falcon_setup.over_hotspot(fid, ssid, password)
    else:
        ok, message = falcon_setup.over_network(fid, text_field(data, "host", 64), ssid, password)
    return jsonify(ok=ok, message=message, error=None if ok else message), 200 if ok else 400


# --- Audio source ------------------------------------------------------

@app.route("/api/audio-source", methods=["POST"])
@api_endpoint
def api_audio_source():
    """Set the audio mode — 'off', 'cam1', 'active', or 'usb:<device_id>'."""
    data = request.get_json(force=True, silent=True) or {}
    mode = text_field(data, "mode", 200)

    if mode not in ("off", "cam1", "active") and not (mode.startswith("usb:") and len(mode) > 4):
        return jsonify({
            "ok": False,
            "error": "mode must be 'cam1', 'active', or 'usb:<device_id>'",
        }), 400

    log.info("Audio source change requested: %s", mode)
    success, msg = set_audio_source(mode)
    status_code = 200 if success else 502
    return jsonify({"ok": success, "message": msg, "audio_source": mode}), status_code


@app.route("/api/audio/levels", methods=["GET"])
@api_endpoint
def api_audio_levels():
    """Peak/RMS levels in dBFS for each input (cameras, microphones) and the program
    output. Polled several times a second by the meters, so it only reads cached values."""
    return jsonify(ok=True, levels=get_audio_levels(), mixer=get_mixer(), **media_engine.meter_status())


@app.route("/api/audio/mix", methods=["POST"])
@api_endpoint
def api_audio_mix():
    """Mixer: {"channel": "cam1"|"usb:<id>", "on": bool?, "gain": dB?} or {"follow": bool}.
    Gain changes apply live; switching on a source the relay lacks rebuilds it briefly."""
    data = request.get_json(force=True, silent=True) or {}
    if "follow" in data:
        if type(data["follow"]) is not bool:
            raise ValueError("follow must be true or false")
        success, msg = set_follow(data["follow"])
    else:
        channel = text_field(data, "channel", 200)
        on, gain = data.get("on"), data.get("gain")
        if on is not None and type(on) is not bool:
            raise ValueError("on must be true or false")
        if gain is not None and (type(gain) not in (int, float) or not math.isfinite(gain)):
            raise ValueError("gain must be a number of dB")
        if on is None and gain is None:
            raise ValueError("Provide on and/or gain")
        success, msg = set_mix(channel, on=on, gain=gain)
    return jsonify({"ok": success, "message": msg, "mixer": get_mixer()}), 200 if success else 502


@app.route("/api/audio/mute", methods=["POST"])
@api_endpoint
def api_audio_mute():
    """Master mute {"muted": bool}: silences every source live, keeping the mixer."""
    data = request.get_json(force=True, silent=True) or {}
    if type(data.get("muted")) is not bool:
        raise ValueError("muted must be true or false")
    log.info("Audio %s requested", "mute" if data["muted"] else "unmute")
    success, msg = set_mute(data["muted"])
    return jsonify({"ok": success, "message": msg, "mixer": get_mixer()}), 200 if success else 502


@app.route("/api/audio/mic-delay", methods=["POST"])
@api_endpoint
def api_audio_mic_delay():
    """{"ms": 0-3000}: delay USB microphones to match the camera picture."""
    data = request.get_json(force=True, silent=True) or {}
    log.info("Microphone delay %s ms requested", data.get("ms"))
    success, msg = set_mic_delay(data.get("ms"))
    return jsonify({"ok": success, "message": msg, "mixer": get_mixer()}), 200 if success else 400


@app.route("/api/audio/gate", methods=["POST"])
@api_endpoint
def api_audio_gate():
    """{"on": bool, "threshold_db": -70..-10}: noise gate on the microphones."""
    data = request.get_json(force=True, silent=True) or {}
    log.info("Noise gate %s requested", data)
    success, msg = set_gate(data.get("on"), data.get("threshold_db"))
    return jsonify({"ok": success, "message": msg, "mixer": get_mixer()}), 200 if success else 400


@app.route("/api/audio/outputs", methods=["GET"])
@api_endpoint
def api_audio_outputs():
    """Sound outputs (headsets, headphones, speakers) the monitor can play on."""
    return jsonify({"ok": True, "outputs": get_audio_outputs()})


@app.route("/api/audio/monitor", methods=["POST"])
@api_endpoint
def api_audio_monitor():
    """{"on": bool, "mode": "nomic"|"full", "output": sink}: listen in the headset."""
    data = request.get_json(force=True, silent=True) or {}
    log.info("Headset monitor %s requested", {k: data.get(k) for k in ("on", "mode", "output")})
    success, msg = set_monitor(data.get("on"), data.get("mode"), data.get("output"))
    return jsonify({"ok": success, "message": msg, "mixer": get_mixer()}), 200 if success else 400


@app.route("/api/audio/devices", methods=["GET"])
@api_endpoint
def api_audio_devices():
    """Return a list of detected USB audio devices."""
    devices = get_usb_audio_devices()
    return jsonify({"ok": True, "devices": devices})


# --- Scoreboard --------------------------------------------------------

@app.route("/api/scoreboard/update", methods=["POST"])
@api_endpoint
def api_scoreboard_update():
    """Update team names and/or scores, then rewrite the overlay file."""
    data = request.get_json(force=True, silent=True) or {}

    updates = {}
    if "source" in data:
        if data["source"] not in ("builtin", "score67"):
            raise ValueError("Choose built-in or Score67 scoreboard")
        updates["source"] = data["source"]
    if "overlay_url" in data:
        updates["overlay_url"] = normalize_url(data["overlay_url"])
    if "visible" in data:
        if type(data["visible"]) is not bool:
            raise ValueError("visible must be true or false")
        updates["visible"] = data["visible"]
    for field in ("home_name", "away_name"):
        if field in data:
            # Team names are shown exactly as typed; empty falls back to Home / Guest.
            updates[field] = text_field(data, field, 40) or default_team_name(field)
    for field in ("home_score", "away_score"):
        if field in data:
            value = data[field]
            if type(value) is not int or not 0 <= value <= 999:
                raise ValueError("Scores must be integers between 0 and 999")
            updates[field] = value
    score_changed = False
    with _scoreboard_lock:
        if "delta" in data:
            if data.get("team") not in ("home", "away") or type(data["delta"]) is not int or data["delta"] not in (-1, 1):
                raise ValueError("Score adjustment requires team and delta (+1 or -1)")
            key = data["team"] + "_score"
            updates[key] = max(0, min(999, _scoreboard[key] + data["delta"]))
            score_changed = updates[key] != _scoreboard[key]
        candidate = dict(_scoreboard, **updates)
        if candidate["source"] == "score67" and not candidate["overlay_url"]:
            raise ValueError("Paste the Score67 OBS overlay link first")
        _scoreboard.update(updates)
        browser_overlay.configure(_scoreboard["source"], _scoreboard["visible"], _scoreboard["overlay_url"])

    _write_scoreboard_file()
    _save_match()
    if score_changed:
        _auto_goal_marker(data["team"], data["delta"])
    log.info("Scoreboard updated (source=%s, visible=%s)", _scoreboard["source"], _scoreboard["visible"])
    return jsonify({"ok": True, "scoreboard": _get_scoreboard_state()})


@app.route("/api/scoreboard/clock", methods=["POST"])
@api_endpoint
def api_scoreboard_clock():
    """
    Control the match clock.

    Accepts JSON with "action": start | pause | reset | set_half | adjust | set
    For set_half, also accepts "half": 1 or 2 and optional "minutes" (half length, 10-60)
    set_half_length: "minutes" (10-60) without touching the clock.
    set_added: "minutes" (0-15) of announced added time for the current half (0 hides it).
    For adjust, "seconds" to add (negative to subtract); for set, "seconds" of match time.
    adjust and set keep the clock running or paused as it was.
    """
    data = request.get_json(force=True, silent=True) or {}
    action = text_field(data, "action", 20).lower()

    if action not in ("start", "pause", "reset", "set_half", "set_half_length", "set_added", "adjust", "set"):
        return jsonify({
            "ok": False,
            "error": "action must be one of: start, pause, reset, set_half, set_half_length, set_added, adjust, set",
        }), 400
    minutes = data.get("minutes")
    if action == "set_half_length" or (action == "set_half" and minutes is not None):
        if type(minutes) is not int or not 10 <= minutes <= 60:
            raise ValueError("Half length must be a whole number of minutes between 10 and 60")
    if action == "set_added" and (type(minutes) is not int or not 0 <= minutes <= 15):
        raise ValueError("Added time must be a whole number of minutes between 0 and 15")
    if action in ("adjust", "set"):
        seconds = data.get("seconds")
        low = -3600 if action == "adjust" else 0
        if type(seconds) is not int or not low <= seconds <= 7200:
            raise ValueError(f"seconds must be a whole number between {low} and 7200")

    if action == "set_half" and (type(data.get("half")) is not int or data["half"] not in (1, 2)):
        raise ValueError("Half must be 1 or 2")

    with _clock_lock:
        if action == "start":
            if not _clock["running"]:
                _clock["start_ts"] = time.monotonic()
                _clock["running"] = True
                log.info("Match clock started (elapsed so far: %.1fs)", _clock["elapsed"])

        elif action == "pause":
            if _clock["running"]:
                _clock["elapsed"] += time.monotonic() - _clock["start_ts"]
                _clock["start_ts"] = None
                _clock["running"] = False
                log.info("Match clock paused at %.1fs", _clock["elapsed"])

        elif action == "reset":
            _clock["running"] = False
            _clock["elapsed"] = 0.0
            _clock["start_ts"] = None
            _clock["half"], _clock["added"] = 1, 0
            log.info("Match clock reset to 00:00")

        elif action in ("adjust", "set"):
            target = max(0.0, (_clock_elapsed() if action == "adjust" else 0.0) + data["seconds"])
            _clock["elapsed"] = target
            if _clock["running"]:
                _clock["start_ts"] = time.monotonic()
            log.info("Match clock %s to %s", "adjusted" if action == "adjust" else "set",
                     _format_clock(target))

        elif action == "set_half_length":
            _clock["half_length"] = minutes
            log.info("Half length set to %d min", minutes)

        elif action == "set_added":
            _clock["added"] = minutes
            log.info("Added time: %d min", minutes)

        elif action == "set_half":
            if minutes is not None:
                _clock["half_length"] = minutes
            half = data.get("half", 2)
            try:
                half = int(half)
            except (ValueError, TypeError):
                half = 2
            _clock["half"], _clock["added"] = half, 0
            if half == 2:
                _clock["elapsed"] = _clock["half_length"] * 60.0
                _clock["running"] = False
                _clock["start_ts"] = None
                log.info("Match clock set to %d:00 for 2nd half", _clock["half_length"])
            else:
                _clock["elapsed"] = 0.0
                _clock["running"] = False
                _clock["start_ts"] = None
                log.info("Match clock set to 00:00 for 1st half")

    _write_scoreboard_file()
    _save_match()
    return jsonify({"ok": True, "scoreboard": _get_scoreboard_state()})


@app.route("/api/scoreboard/preview", methods=["GET"])
@api_endpoint
def api_scoreboard_preview():
    return send_file(browser_overlay.path, mimetype="image/png", conditional=False)


@app.route("/api/scoreboard", methods=["GET"])
@api_endpoint
def api_scoreboard_get():
    """Return current scoreboard + clock state."""
    return jsonify({"ok": True, "scoreboard": _get_scoreboard_state()})


# Runtime services are explicit: importing the module starts no processes.
@app.route("/api/encoder", methods=["POST"])
@api_endpoint
def api_encoder():
    """{"encoder": "software"|"intel"|"nvidia"} (or the older {"hardware": bool} = intel/software)."""
    data = request.get_json(force=True, silent=True) or {}
    if "encoder" in data:
        kind = text_field(data, "encoder", 10)
    elif type(data.get("hardware")) is bool:
        kind = "intel" if data["hardware"] else "software"
    else:
        raise ValueError("encoder must be software, intel or nvidia")
    log.info("Encoder requested: %s", kind)
    success, msg = set_hardware_encoding(kind)
    return jsonify({"ok": success, "message": msg, "encoder": get_stream_status()["encoder"]}), 200 if success else 409


RUNTIME_DIR = Path(__file__).resolve().parent / "data"
MATCH_PATH = RUNTIME_DIR / "match.json"
CLOCK_RESUME_MAX = 600  # seconds of downtime after which a running clock is not resumed
# A saved match older than this is a finished one: the next start begins with Home 0:0 Guest
# and a clock at 00:00. Within it (crash, laptop restart on match day) everything continues.
MATCH_RESTORE_MAX = 6 * 3600
_MATCH_FIELDS = ("home_name", "home_score", "away_name", "away_score", "half", "clock_elapsed_secs")
_match_changed = {"at": None, "content": None}  # last change of names, score or clock
_workers_stop = threading.Event()
_init_lock = threading.Lock()
_workers = []
_diagnostics = {}
_initialization_error = None

def text_field(data, field, limit, default=""):
    value = data.get(field, default)
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f"{field} must be text of at most {limit} characters without control characters")
    return value.strip()

def _save_match():
    with _scoreboard_lock:
        state = _get_scoreboard_state()
        now = time.time()
        state["saved_at"] = now  # lets a restart continue a running clock
        # changed_at = when the match itself last changed (the file is rewritten every 5 s).
        content = tuple(state.get(k) for k in _MATCH_FIELDS)
        if _match_changed["at"] is None or content != _match_changed["content"] or state.get("clock_running"):
            _match_changed["at"] = now
        _match_changed["content"] = content
        state["changed_at"] = _match_changed["at"]
        MATCH_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=MATCH_PATH.parent)
        try:
            with os.fdopen(fd, "w") as output:
                json.dump(state, output)
            os.replace(temporary, MATCH_PATH)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

def _restore_match():
    if not MATCH_PATH.exists():
        return
    try:
        state = json.loads(MATCH_PATH.read_text())
        for field in ("home_name", "away_name"):
            text_field(state, field, 40)
        for field in ("home_score", "away_score"):
            if type(state[field]) is not int or not 0 <= state[field] <= 999:
                raise ValueError("Invalid persisted score")
        elapsed = float(state["clock_elapsed_secs"])
        if not math.isfinite(elapsed) or elapsed < 0 or state["half"] not in (1, 2):
            raise ValueError("Invalid persisted clock")
        state.setdefault("source", "builtin")
        state["overlay_url"] = normalize_url(state.get("overlay_url", ""))
        if state["source"] not in ("builtin", "score67") or (state["source"] == "score67" and not state["overlay_url"]):
            raise ValueError("Invalid persisted scoreboard source")
        state.setdefault("visible", True)  # saved matches from before the visibility control
        if type(state["visible"]) is not bool:
            raise ValueError("Invalid persisted scoreboard visibility")
        changed_at = state.get("changed_at", state.get("saved_at"))  # files before changed_at: saved_at
        fresh = type(changed_at) in (int, float) and math.isfinite(changed_at) and 0 <= time.time() - changed_at <= MATCH_RESTORE_MAX
        half_length = state.get("half_length", 45)  # saved before half length existed
        if type(half_length) is not int or not 10 <= half_length <= 60:
            half_length = 45
        with _scoreboard_lock:
            if not fresh:
                # Old match: keep only the setup (scoreboard source, overlay, visibility); names
                # and half length come from the Settings tab defaults (set in initialize()).
                _scoreboard.update({key: state[key] for key in ("source", "overlay_url", "visible")})
                log.info("Saved match is older than %d h: starting with %s 0:0 %s", MATCH_RESTORE_MAX // 3600,
                         _scoreboard["home_name"], _scoreboard["away_name"])
                return
            _scoreboard.update({key: state[key] for key in _scoreboard})
            # Keep the restored age: an untouched match must not look new after each restart.
            _match_changed["at"] = changed_at
            _match_changed["content"] = tuple(state.get(k) for k in _MATCH_FIELDS)
            # A clock that was running keeps running through a crash or restart: the match
            # went on. After a long gap (the laptop was put away) it stays paused instead.
            saved_at, gap = state.get("saved_at"), None
            if state.get("clock_running") is True and type(saved_at) in (int, float) and math.isfinite(saved_at):
                gap = time.time() - saved_at
            resume = gap is not None and 0 <= gap <= CLOCK_RESUME_MAX
            _clock.update(running=resume, elapsed=elapsed + (gap if resume else 0.0),
                          start_ts=time.monotonic() if resume else None,
                          half=state["half"], half_length=half_length,
                          added=state["added"] if type(state.get("added")) is int and 0 <= state["added"] <= 15 else 0)
            if resume:
                log.info("Match clock resumed at %s after a %.0f s restart", _format_clock(_clock["elapsed"]), gap)
    except (ValueError, KeyError, OSError, TypeError):
        log.exception("Cannot restore saved match")

def _scoreboard_wait():
    """Seconds until the scoreboard text is written again. A running clock is written just
    after each of its seconds begins, so every second stays on screen equally long."""
    with _clock_lock:
        if not _clock["running"]:
            return .5
        return min(.5, 1 - _clock_elapsed() % 1 + .02)


def _overlay_worker():
    saved = time.monotonic()
    while not _workers_stop.wait(_scoreboard_wait()):
        try:
            _write_scoreboard_file()
            if time.monotonic() - saved >= 5:
                saved = time.monotonic()
                _save_match()
                _save_live_state()
        except Exception:  # this thread also keeps the clock and the crash checkpoint alive
            log.exception("Cannot update scoreboard")


# --- Resume after a crash or restart -------------------------------------
# While live or recording, what is needed to continue is saved every 5 s. STOP (nothing
# wanted any more) removes it; a crash, kill or logout leaves it, and the next start
# within RESUME_MAX continues the broadcast by itself.
RESUME_MAX = 600
_resume_pending = None


def _live_state_path():
    return RUNTIME_DIR / "live-state.json"


_checkpoint_lock = threading.Lock()
_resume_control_lock = threading.Lock()


def _save_live_state(include_pending=False):
    with _checkpoint_lock:
        _write_live_checkpoint(include_pending)


def _write_live_checkpoint(include_pending):
    state = resume_state()
    path = _live_state_path()
    if state is None and include_pending and _resume_pending is not None:
        state = dict(_resume_pending)
    if state is None:
        if _resume_pending is None:  # not while a resume is still to come
            path.unlink(missing_ok=True)
        return
    state["saved_at"] = time.time()
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")  # 0600: holds stream keys
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(state, output)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _load_resume():
    """The broadcast to continue, if the app went down while live within RESUME_MAX."""
    try:
        state = json.loads(_live_state_path().read_text())
        age = time.time() - float(state["saved_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not 0 <= age <= RESUME_MAX or not isinstance(state, dict):
        log.info("Not resuming the broadcast: it ended %.0f s ago", age)
        _live_state_path().unlink(missing_ok=True)
        return None
    return state


def _resume_broadcast(state, wait=90):
    """Wait for MediaMTX and a camera, then go live again."""
    global _resume_pending
    try:
        deadline = time.monotonic() + wait
        while not _workers_stop.is_set() and time.monotonic() < deadline:
            if _resume_pending is not state:
                return
            cameras = get_camera_status() if get_mediamtx_running() else {}
            if any(cameras.get(c) for c in CAMERA_IDS):
                break
            _workers_stop.wait(1)
        if _workers_stop.is_set():
            return
        with _resume_control_lock:
            if _resume_pending is not state:
                return
            ok, message = resume(state, title=_match_title())
            _resume_pending = None
        log.log(logging.INFO if ok else logging.WARNING, "Resuming the broadcast after a restart: %s", message)
        if not ok and state.get("session"):
            recordings.finalize(state["session"])
    except Exception:
        log.exception("Resuming the broadcast failed")
    finally:
        _resume_pending = None

def _diagnostics_worker():
    global _diagnostics
    while not _workers_stop.is_set():
        try:
            network = _network_status()
            audio_devices = get_usb_audio_devices()
            set_mic_devices(audio_devices)
            _diagnostics = {"network": network,
                            "audio_devices": audio_devices,
                            "firewall": get_firewall_status(network), "updated_at": time.time()}
        except Exception:
            log.exception("Diagnostics failed")
        _workers_stop.wait(5)

def _background_init():
    global _initialization_error
    try:
        init_mediamtx()
    except Exception as exc:
        _initialization_error = str(exc)
        log.exception("MediaMTX initialization failed")

def _recover_recordings():
    """A recording interrupted by a crash or restart is joined into its MP4 now, unless
    the broadcast resumes: then it continues in the same session."""
    resuming = (_resume_pending or {}).get("session") if (_resume_pending or {}).get("record") else None
    try:
        recordings.recover()
        for item in recordings.list_sessions():
            if item["state"] == "unfinished" and item["id"] != resuming:
                recordings.finalize(item["id"])
    except Exception:
        log.exception("Recording recovery failed")
    if _resume_pending:
        _resume_broadcast(_resume_pending)

def initialize():
    RUNTIME_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    password_file = RUNTIME_DIR / "operator-password"
    user_file = RUNTIME_DIR / "operator-user"
    if "MCC_OPERATOR_USER" not in os.environ and user_file.exists():
        app.config["OPERATOR_USER"] = user_file.read_text().strip() or "operator"
    if not app.config["OPERATOR_PASSWORD"]:
        if not password_file.exists():
            fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as output:
                output.write(secrets.token_urlsafe(24))
        app.config["OPERATOR_PASSWORD"] = password_file.read_text().strip()
        log.info("Login as %s; password is in %s", app.config["OPERATOR_USER"], password_file)
    settings_store.load()
    camera_identity.load(RUNTIME_DIR / "camera-bindings.json")
    camera_control.load_tuning(RUNTIME_DIR / "camera-tuning.json")
    follow_rating.LOG_FILE = RUNTIME_DIR / "follow-rating.csv"
    follow_experiment.LOG_FILE = RUNTIME_DIR / "follow-experiment.csv"
    _apply_match_defaults()
    try:
        recordings.configure_storage(settings_store.get("recordings_dir"), settings_store.get("min_free_gb"))
    except ValueError as exc:  # e.g. a USB disk that is not plugged in: record into the default folder
        log.warning("%s; recording into %s", exc, recordings.DEFAULT_DIR)
        recordings.configure_storage("", settings_store.get("min_free_gb"))
    _restore_match()
    global _resume_pending
    _resume_pending = _load_resume()
    if _resume_pending:
        log.info("The app stopped while live; resuming the broadcast once a camera is back")
    load_audio_setting()
    load_camera_setting()
    # Back on air with the camera selected before the restart (once it publishes).
    media_engine.load_program_setting(RUNTIME_DIR / "program.json")
    load_recording_setting()
    start_monitor_worker()  # plays in the headset once MediaMTX runs, if listening was on
    ai_director.autostart()  # rates the match cameras if it was switched on last time
    threading.Thread(target=load_encoder_setting, daemon=True).start()  # test-encodes: not on the start path
    threading.Thread(target=_recover_recordings, daemon=True).start()
    browser_overlay.start()
    browser_overlay.configure(_scoreboard["source"], _scoreboard["visible"], _scoreboard["overlay_url"])
    _write_scoreboard_file()
    for target in (_overlay_worker, _diagnostics_worker, _background_init, _analytics_worker):
        worker = threading.Thread(target=target, daemon=True)
        _workers.append(worker)
        worker.start()

def shutdown():
    _workers_stop.set()
    media_engine.disarm()
    if media_engine.sync_monitor.switcher:
        media_engine.sync_monitor.switcher.stop()
    media_engine.sync_monitor.stop(wait=True)
    # Join initialization before cleaning up a process it may be starting.
    for worker in _workers:
        worker.join(timeout=2)
    with _init_lock:
        shutdown_all()
    ai_director.stop()
    browser_overlay.stop()
    discovery.stop()
    _save_match()

if __name__ == "__main__":
    from waitress import serve
    initialize()
    atexit.register(shutdown)
    def terminate(signum, frame):
        if signum == signal.SIGINT:  # Ctrl+C is a deliberate quit: do not resume next start
            _live_state_path().unlink(missing_ok=True)
            globals()["_resume_pending"] = None
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    # Logging out closes the terminal: SIGHUP used to kill the app without saving anything.
    signal.signal(signal.SIGHUP, terminate)
    # Camera phones find the dashboard by this announcement instead of a typed address.
    discovery.start(5000)
    serve(app, host=os.environ.get("MCC_BIND", "0.0.0.0"), port=5000, threads=16)
