"""Putting an XbotGo Falcon onto a Wi-Fi network from the dashboard ("Set up Falcon").

A Falcon keeps its own hotspot (name = its id, e.g. Xbt-F-1a2b3c) and can join one Wi-Fi as a
client. It only saves a network it can see and join at that moment (tested, firmware 6.2.1:
an absent network is answered with UC01 after about 19 s and not saved). Two routes:

  over the network   the Falcon is already reachable (home Wi-Fi, router): the new network is
                     sent over that connection. Works for the dashboard's own hotspot too when
                     this computer has a second connection (cable).
  over its hotspot   the Falcon is on no network: this computer's Wi-Fi joins the Falcon's
                     hotspot for a moment (password computed from the name), sends the network
                     and goes back to where it was. The Wi-Fi adapter must be free for that, so
                     not while it runs the dashboard's hotspot.
"""
import re
import time

import falcon
import falcon_bridge
import falcon_cameras
from network_manager import run_cmd, _nmcli_fields

SETUP_PROFILE = "Matchday-Falcon-Setup"


def nearby():
    """Falcon ids whose hotspot this computer's Wi-Fi sees right now, strongest first."""
    ok, raw = run_cmd(["nmcli", "-t", "-f", "SSID,SIGNAL", "device", "wifi", "list", "--rescan", "auto"], timeout=20)
    seen = {}
    for line in raw.splitlines() if ok else []:
        parts = _nmcli_fields(line)
        if len(parts) == 2 and falcon.is_falcon_id(parts[0]):
            seen[parts[0]] = max(seen.get(parts[0], 0), int(parts[1]) if parts[1].isdigit() else 0)
    return sorted(seen, key=lambda fid: -seen[fid])


def _wifi_devices():
    """[(device, state, connection)] of this computer's Wi-Fi adapters."""
    ok, raw = run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"])
    devices = []
    for line in raw.splitlines() if ok else []:
        parts = _nmcli_fields(line)
        if len(parts) == 4 and parts[1] == "wifi":
            devices.append((parts[0], parts[2], parts[3]))
    return devices


def _is_access_point(connection):
    ok, mode = run_cmd(["nmcli", "-g", "802-11-wireless.mode", "connection", "show", connection])
    return ok and mode.strip() == "ap"


def candidates():
    """Falcons that can be set up: [{"id", "route": "network"|"hotspot", "host"}]. A Falcon
    reachable on a network is listed with that route (it is the gentler one)."""
    found = {f["id"]: {"id": f["id"], "route": "network", "host": f["host"]} for f in falcon_cameras.find(fresh=True)}
    for fid in nearby():
        found.setdefault(fid, {"id": fid, "route": "hotspot", "host": falcon.HOTSPOT_HOST})
    return list(found.values())


def _check(ssid, password):
    if not ssid or len(ssid.encode()) > 32:
        return "Enter the Wi-Fi name (at most 32 characters)"
    if password and not 8 <= len(password) <= 63:
        return "A Wi-Fi password has 8 to 63 characters"
    return None


def _send(host, ssid, password, expect_id):
    """Send the network to the Falcon at host; (ok, text). The Falcon answers after its join
    attempt (up to about 20 s). When it leaves the network we reached it on, no answer arrives:
    then it is looked up on the local networks."""
    try:
        link = falcon_bridge.Link(host, timeout=8)
    except OSError as exc:
        return False, f"Could not reach the Falcon: {exc}"
    try:
        info = falcon.parse_version(link.request("AZR", "AZA", b"\x01", 4) or b"")
        if not info or info["id"] != expect_id:
            return False, "The device at that address is not this Falcon"
        answer = link.request("ULWCR", "ULWCA", falcon.wifi_config(ssid, password), 30)
    finally:
        link.close()
    if answer:
        ok, text = falcon.wifi_result(answer.decode("utf-8", "replace"))
        if not ok and "wrong Wi-Fi password" in text:
            text = "The Falcon could not join: wrong password, or that Wi-Fi is not in range of the Falcon"
        return ok, text
    time.sleep(3)
    if any(f["id"] == expect_id for f in falcon_cameras.find(fresh=True)):
        return True, "The Falcon changed networks and was found again"
    return False, "No answer from the Falcon. If it joined the Wi-Fi, connect this computer to that network and search again."


def over_network(fid, host, ssid, password):
    """Route 1: the Falcon is reachable at host."""
    problem = _check(ssid, password)
    if problem:
        return False, problem
    return _send(host, ssid, password, fid)


def over_hotspot(fid, ssid, password):
    """Route 2: join the Falcon's own hotspot with this computer's Wi-Fi, send, go back."""
    problem = _check(ssid, password)
    if problem:
        return False, problem
    if not falcon.is_falcon_id(fid):
        return False, "Not a Falcon id"
    devices = _wifi_devices()
    if not devices:
        return False, "This computer has no Wi-Fi adapter"
    free = [d for d in devices if not (d[2] and d[1] == "connected" and _is_access_point(d[2]))]
    if not free:
        return False, ("The Wi-Fi adapter is running the dashboard's hotspot. Stop the hotspot for the setup, "
                       "or set the Falcon up once with the Matchday Camera app.")
    device, _, previous = free[0]
    run_cmd(["nmcli", "connection", "delete", SETUP_PROFILE])  # left over from an interrupted setup
    ok, out = run_cmd(["nmcli", "device", "wifi", "connect", fid, "password", falcon.hotspot_password(fid),
                       "ifname", device, "name", SETUP_PROFILE], timeout=45)
    if not ok:
        _restore(device, previous)
        reason = "it is not in range" if re.search(r"No network with SSID|not found", out) else "the connection failed"
        return False, f"Could not join the Falcon's hotspot {fid}: {reason}"
    try:
        return _send(falcon.HOTSPOT_HOST, ssid, password, fid)
    finally:
        _restore(device, previous)


def _restore(device, previous):
    """Leave the Falcon's hotspot and reconnect what the adapter was on."""
    run_cmd(["nmcli", "connection", "delete", SETUP_PROFILE])
    if previous:
        run_cmd(["nmcli", "connection", "up", previous, "ifname", device], timeout=30)
