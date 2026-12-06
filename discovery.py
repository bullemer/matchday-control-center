"""Announces the dashboard on the local network so camera phones find it by themselves.

Matchday Camera (Android and iPhone) looks for the service type below and connects to whoever
answers, so the phone needs no address typed in or copied over when the network changes.
The TXT record tells the camera apps the ports and the version of the camera interface
(see docs/camera-interface.md).
Uses the system's Avahi (`avahi-publish-service`); without it the dashboard still
works and phones fall back to an address entered by hand.
"""
import logging
import shutil
import socket
import subprocess

SERVICE_TYPE = "_matchday._tcp"
API_VERSION = 1      # camera interface version, docs/camera-interface.md
SRT_PORT = 8890      # MediaMTX SRT (all camera slots, told apart by streamid)
RTMP_PORT = 1935

log = logging.getLogger(__name__)
_process = None


def command(port, name=None, tool="avahi-publish-service"):
    name = name or f"Matchday Control Center on {socket.gethostname()}"
    # Avahi refuses names longer than 63 bytes.
    name = name.encode()[:63].decode(errors="ignore")
    return [tool, name, SERVICE_TYPE, str(port), "path=/", f"api={API_VERSION}", f"srt={SRT_PORT}", f"rtmp={RTMP_PORT}"]


def start(port=5000, popen=subprocess.Popen, which=shutil.which):
    """Starts the announcement. Returns True when it is running."""
    global _process
    stop()
    tool = which("avahi-publish-service")
    if not tool:
        log.warning("avahi-publish-service not found: phones cannot find the dashboard by themselves")
        return False
    try:
        _process = popen(command(port, tool=tool), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        log.warning("Could not announce the dashboard on the network: %s", error)
        return False
    return True


def running():
    return _process is not None and _process.poll() is None


def stop():
    global _process
    process, _process = _process, None
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
