"""Operator-approved phone and mount assignments. Call under camera_control's report lock."""
import json
import os
import time
import uuid

import falcon_cameras

_path = None
_bindings = {}
_conflicts = {}


class Conflict(ValueError):
    pass


def identifier(value):
    if not isinstance(value, str):
        raise ValueError("Expected a camera UUID")
    parsed = uuid.UUID(value)
    if not parsed.int or str(parsed) != value.lower():
        raise ValueError("Expected a non-empty camera UUID")
    return str(parsed)


def identity(data):
    if "installation_id" not in data and "mount_id" not in data:
        return None
    item = {"installation_id": identifier(data.get("installation_id"))}
    if "mount_id" in data:
        item["mount_id"] = identifier(data["mount_id"])
    return item


def load(path):
    global _path, _bindings
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        saved = {}
    # Do not silently unlock all cameras if the file is damaged.
    result = {}
    for cam, entry in saved.items():
        item = identity(entry)
        if not item or owner(item, result):
            raise ValueError("Invalid or duplicate camera binding")
        result[cam] = item
    _path, _bindings = path, result
    _conflicts.clear()


def owner(item, bindings):
    return next((cam for cam, bound in bindings.items()
                 if any(bound.get(key) == value for key, value in item.items())), None)


def check(cam, item):
    if falcon_cameras.assigned(cam):
        raise Conflict("This slot belongs to a direct Falcon")
    if cam in _bindings and _bindings[cam] != item:
        _conflicts[cam] = time.monotonic()
        raise Conflict("Different phone or mount. Check the slot in Control Center.")
    other = owner(item, _bindings) if item else None
    if other and other != cam:
        raise Conflict(f"Phone or mount already bound to {other}")


def change(cam, item, release):
    global _bindings
    if not item:
        raise ValueError("A device ID is required")
    updated = dict(_bindings)
    if release:
        if updated.get(cam) != item:
            raise Conflict("Binding changed. Refresh the camera card.")
        del updated[cam]
    else:
        check(cam, item)
        updated[cam] = item
    _path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = _path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "w") as out:
        json.dump(updated, out, indent=2)
    os.replace(tmp, _path)
    _bindings = updated
    _conflicts.pop(cam, None)


def status():
    return {cam: dict(item, conflict=time.monotonic() - _conflicts.get(cam, -100) < 45)
            for cam, item in _bindings.items()}
