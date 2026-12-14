"""Loopback test with two real RTSP readers and a known 12-frame visual delay."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media_engine as media
from camera_sync import Monitor


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main(folder):
    api, rtsp = free_port(), free_port()
    while api == rtsp:
        rtsp = free_port()
    base = f"rtsp://127.0.0.1:{rtsp}"
    media.MEDIAMTX_API = f"http://127.0.0.1:{api}"
    config = folder / "test.yml"
    config.write_text(json.dumps(dict(logLevel="warn", api=True, apiAddress=f"127.0.0.1:{api}",
        rtspAddress=f"127.0.0.1:{rtsp}", rtspTransports=["tcp"], rtmp=False, hls=False,
        webrtc=False, srt=False, moq=False, paths={"cam1": {}, "cam2": {}})))
    monitor = Monitor(base, media._recovery.generations)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i", "color=black:size=320x180:rate=30"]
    for cam, delay in [("cam1", 0), ("cam2", 12)]:
        periods = [(180, 210), (258, 291), (354, 396), (450, 486)]
        enabled = "+".join(f"between(n,{a+delay},{b+delay-1})" for a, b in periods)
        cmd += ["-map", "0:v", "-vf", f"drawbox=color=white:t=fill:enable='{enabled}'",
                "-c:v", "libx264", "-preset", "ultrafast", "-g", "30",
                "-rtsp_transport", "tcp", "-f", "rtsp", f"{base}/{cam}"]
    server = subprocess.Popen([media.MEDIAMTX_BIN, str(config)], cwd=folder)
    try:
        time.sleep(.6)
        assert server.poll() is None
        publisher = subprocess.Popen(cmd)
        try:
            monitor.start(["cam1", "cam2"], "cam1")
            for _ in range(21):
                time.sleep(1)
                media._camera_status = media._paths()
                media._observe_inputs()
                result = monitor.status()["cameras"]["cam2"]
                if result["state"] == "measured":
                    break
            print(result)
            assert result["state"] == "measured" and abs(result["lag_ms"] - 400) < 80
            # PTS origins may differ when the two readers join on different keyframes.
            assert result["events"] == 8 and result["p95_ms"] < 1000 / 30
        finally:
            monitor.stop(wait=True)
            stop(publisher)
    finally:
        stop(server)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp))
