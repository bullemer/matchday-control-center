"""Which camera slot shows which XbotGo Falcon, and keeping those connections running.

A slot with a Falcon needs no phone: the dashboard pulls the Falcon's picture itself
(falcon_bridge) and publishes it to the slot. The assignment (Falcon id, last address, quality)
is saved in data/falcon-cameras.json. sync() is called by the media supervisor every tick: it
starts and stops the connections so that they match the assignment and the media server.
"""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import falcon
import falcon_bridge

SETTING = Path(__file__).resolve().parent / "data/falcon-cameras.json"
# Interfaces that never carry a camera: containers, VPNs, loopback.
_SKIP_INTERFACES = ("lo", "docker", "br-", "veth", "virbr", "tun", "tap", "wg", "tailscale", "zt")
SEARCH_EVERY = 20  # seconds between network searches for a Falcon that is not found

_lock = threading.RLock()
_assigned = None          # cam -> {"id", "host", "quality"}
_running = {}             # cam -> FalconCamera
_search = {"at": 0.0, "found": []}
_search_lock = threading.Lock()


# ---------------------------------------------------------------- settings
def _clean(entry):
    if not isinstance(entry, dict) or not falcon.is_falcon_id(entry.get("id")):
        return None
    host = entry.get("host") if isinstance(entry.get("host"), str) else ""
    quality = entry.get("quality") if entry.get("quality") in falcon.QUALITIES else falcon.DEFAULT_QUALITY
    return {"id": _canonical(entry["id"]), "host": host[:64], "quality": quality}


def _canonical(fid):
    return "Xbt-F-" + fid.strip()[6:].lower()


def _load():
    global _assigned
    if _assigned is None:
        try:
            saved = json.loads(SETTING.read_text())
        except (OSError, ValueError):
            saved = {}
        _assigned = {}
        for cam, entry in (saved.items() if isinstance(saved, dict) else ()):
            clean = _clean(entry)
            if clean:
                _assigned[cam] = clean
    return _assigned


def _save():
    SETTING.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = SETTING.with_suffix(".tmp")
    tmp.write_text(json.dumps(_assigned, indent=1))
    os.replace(tmp, SETTING)


def assigned(cam=None):
    """All assignments {cam: {"id", "host", "quality"}}, or one camera's (None if it has no Falcon)."""
    with _lock:
        data = {c: dict(v) for c, v in _load().items()}
    return data if cam is None else data.get(cam)


def assign(cam, fid, host="", quality=None, cameras=()):
    """Give a slot to a Falcon. A Falcon serves one slot: it is taken from any other."""
    if cameras and cam not in cameras:
        return False, "Invalid camera"
    if not falcon.is_falcon_id(fid):
        return False, "Not a Falcon id (Xbt-F- and six hex digits)"
    if quality is not None and quality not in falcon.QUALITIES:
        return False, "Unknown quality"
    fid = _canonical(fid)
    with _lock:
        data = _load()
        for other in [c for c, v in data.items() if v["id"] == fid and c != cam]:
            del data[other]
        previous = data.get(cam) or {}
        data[cam] = {"id": fid, "host": host or (previous.get("host", "") if previous.get("id") == fid else ""),
                     "quality": quality or previous.get("quality") or falcon.DEFAULT_QUALITY}
        _save()
        _stop(cam)  # restarts with the new settings at the next sync
    return True, f"{fid} is now this camera"


def remove(cam):
    with _lock:
        if _load().pop(cam, None) is None:
            return False, "This camera has no Falcon"
        _save()
        _stop(cam)
    return True, "Falcon removed from this camera"


def set_quality(cam, quality):
    if quality not in falcon.QUALITIES:
        return False, "Unknown quality"
    with _lock:
        entry = _load().get(cam)
        if not entry:
            return False, "This camera has no Falcon"
        entry["quality"] = quality
        _save()
        running = _running.get(cam)
    if running:
        running.set_quality(quality)  # asks the Falcon for the stream again, no reconnect
    return True, f"Quality: {falcon.quality_label(quality)}"


def set_mode(cam, mode):
    """Switch the Falcon's sport mode. Blocks for a few seconds."""
    with _lock:
        running = _running.get(cam)
    if not running:
        return False, "The Falcon is not connected"
    return running.set_mode(mode)


def record(cam, command):
    """SD recording on the Falcon (start, pause, resume, stop). Blocks for a few seconds."""
    with _lock:
        running = _running.get(cam)
    if not running:
        return False, "The Falcon is not connected"
    return running.record(command)


def recenter(cam):
    with _lock:
        running = _running.get(cam)
    if not running:
        return False, "The Falcon is not connected"
    return running.recenter()


# ---------------------------------------------------------------- finding
def local_networks():
    """IPv4 networks this computer is on that can carry a camera ("192.168.1.0/24", …)."""
    try:
        raw = subprocess.run(["ip", "-j", "-4", "addr", "show", "up"], capture_output=True, text=True, timeout=3).stdout
        interfaces = json.loads(raw or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    networks = []
    for interface in interfaces:
        if str(interface.get("ifname", "")).startswith(_SKIP_INTERFACES):
            continue
        for address in interface.get("addr_info", []):
            if 22 <= address.get("prefixlen", 0) <= 30 and address.get("local"):
                networks.append(f"{address['local']}/{address['prefixlen']}")
    return networks


def find(fresh=True):
    """Falcons on the local networks: [{"id", "host", "firmware", "camera"}], camera = the slot
    that uses it or None. fresh=False may return a search up to SEARCH_EVERY seconds old."""
    with _search_lock:
        if fresh or time.monotonic() - _search["at"] >= SEARCH_EVERY:
            known = [v["host"] for v in assigned().values() if v["host"]]
            _search["found"] = falcon_bridge.discover(local_networks(), known_hosts=known)
            _search["at"] = time.monotonic()
        found = list(_search["found"])
    owners = {v["id"]: c for c, v in assigned().items()}
    return [{"id": f["id"], "host": f["host"], "firmware": f["firmware"], "camera": owners.get(f["id"])} for f in found]


def _find_host(fid):
    return next((f["host"] for f in find(fresh=False) if f["id"] == fid), None)


# ---------------------------------------------------------------- running
def _stop(cam):
    running = _running.pop(cam, None)
    if running:
        running.stop()


def _remember_host(cam, running):
    """Save the address a Falcon was found at, so the next start tries it first."""
    host = running.host
    with _lock:
        entry = _load().get(cam)
        if entry and host and entry["host"] != host and entry["id"] == running.fid:
            entry["host"] = host
            _save()


def sync(media_running, publish_for):
    """Make the running connections match the assignment. publish_for(cam) gives the media
    server's SRT input for that slot: (host, port, stream_id, passphrase)."""
    with _lock:
        wanted = dict(_load()) if media_running else {}
        for cam in [c for c in _running if c not in wanted or _running[c].fid != wanted[c]["id"]]:
            _stop(cam)
        for cam, entry in wanted.items():
            running = _running.get(cam)
            if running is None:
                running = _running[cam] = falcon_bridge.FalconCamera(
                    cam, entry["id"], entry["host"], entry["quality"], publish_for(cam), find=_find_host)
                running.start()
            else:
                _remember_host(cam, running)


def status():
    """{cam: {"id", "quality", "state", "text", "kbps", "fps", "battery", "mode", "modes", …}} for
    every slot with a Falcon. state: off, searching, connecting, waiting, live, error."""
    with _lock:
        out = {}
        for cam, entry in _load().items():
            running = _running.get(cam)
            live = running.status() if running else {"state": "off", "text": "Starts with the media server"}
            out[cam] = {**live, "id": entry["id"], "quality": entry["quality"],
                        "quality_label": falcon.quality_label(entry["quality"])}
            if "mode" in live:
                out[cam]["mode_label"] = falcon.mode_label(live["mode"])
            problem = falcon.record_error((live.get("record") or {}).get("error"))
            if problem:
                out[cam]["record"] = {**live["record"], "problem": problem}
        return out


def options():
    """Choices for the dashboard's selects."""
    return {"qualities": [[key, falcon.quality_label(key)] for key in falcon.QUALITIES],
            "modes": {str(mode): label for mode, label in falcon.MODE_LABELS.items()},
            "problem": falcon_bridge.available()}


def shutdown():
    """Stop every connection and give each a moment to release its Falcon (a Falcon serves one
    controller at a time and would otherwise wait for a timeout)."""
    with _lock:
        stopping = list(_running.values())
        for cam in list(_running):
            _stop(cam)
    for running in stopping:
        running.join(1.5)


def reset_for_tests():
    global _assigned
    shutdown()
    _assigned = None
    _search.update(at=0.0, found=[])
