"""Loopback check of the fast program: real MediaMTX, real encoders, no calibration.

Each synthetic camera carries its number in the picture. Checked: the fast program goes on the
program by itself, cuts arrive at a viewer within a fraction of a second (compared with regular
cuts), a camera that drops out does not stop the program, and Auto cuts on picture scores alone.
Run: venv/bin/python tests/fast_smoke.py [--inputs 3] [--cuts 20] [--height 720]
"""
import argparse
import json
from pathlib import Path
import subprocess as sp
import tempfile
import threading
import time

from sync_smoke import free_port, stop
from aligned_smoke import receive_changes
import media_engine as m
import aligned_frames
from sync_clock import p95


def camera(index, base, size, late_ms=0):
    """One encoder per camera, so a single camera can drop out."""
    filters = [f"drawbox=x=iw*{12 + index}/16:y=0:w=iw/16:h=ih/6:color=white:t=fill",
               "drawbox=x=iw/4:y=ih/2:w=40:h=40:color=white:t=fill:enable='lt(mod(n,30),15)'",
               "scale=" + size.replace("x", ":") + ":flags=neighbor"]
    return sp.Popen(["ffmpeg", "-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i", "color=black:size=320x180:rate=30",
                     "-f", "lavfi", "-i", f"sine=frequency={440 + 110 * index}:sample_rate=48000",
                     "-vf", ",".join(filters), "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2",
                     "-tune", "zerolatency", "-g", "30", "-c:a", "aac", "-ar", "48000", "-muxdelay", str(late_ms / 1000),
                     "-rtsp_transport", "tcp", "-f", "rtsp", f"{base}/cam{index + 1}"])


def wait(condition, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(.1)
    raise AssertionError(f"{what}: {m.production_status()}")


def cuts(cams, count, seen, interval=1.0):
    """count operator cuts round the cameras: ms from the request until a viewer of the
    program has decoded the new camera."""
    times = []
    for i in range(count):
        dest = cams[(cams.index(m.get_active_camera()) + 1) % len(cams)]
        asked = time.monotonic()
        ok, reason = m.switch_camera(dest)
        assert ok, (reason, m.production_status())
        wait(lambda: seen and seen[-1][0] == dest and seen[-1][1] >= asked, 8, f"cut {i} to {dest} never seen")
        times.append((seen[-1][1] - asked) * 1000)
        time.sleep(interval)
    return times


def check_auto(cams, folder):
    """Scores are injected; arming, readiness, hold times and the cut itself are real."""
    import ai_director as ai
    from unittest.mock import patch, MagicMock
    best = cams[1]
    def observations():
        group, _ = aligned_frames.read(aligned_frames.path())
        rows = {c: dict(online=True, frame_t=time.time(), score=80 if c == best else 40, mapped=False) for c in cams}
        return dict(updated=time.time(), cams=rows, aligned=group, geometry=None, play={})
    worker = MagicMock()
    worker.poll.return_value = None
    assert m.switch_camera(cams[0])[0]
    with patch.multiple(ai, _proc=worker, _read_state=observations, OUT=folder, _state_age=lambda: 0,
                        _settings=dict(enabled=True, suggest=True)):
        ai.arm()
        assert m.production_status()["armed"]
        began = time.monotonic()
        while time.monotonic() - began < 25 and m.get_active_camera() != best:
            ai._update_suggestion(direct=True)
            time.sleep(.5)
        assert m.get_active_camera() == best and m._cut_source == "auto", m.production_status()
        print(f"Auto cut to the better picture after {time.monotonic() - began:.1f} s, no pitch map")
        assert m.switch_camera(cams[0])[0]                       # the operator wins ...
        assert not m.director_take(best, observations()["aligned"])[0]   # ... and holds Auto
        assert m.production_status()["armed"] and m._cut_source == "manual"
        m.disarm()
        assert not m.switch_camera(best, source="auto")[0]


def run(args, folder):
    api, rtsp, rtmp = ports = [free_port() for _ in range(3)]
    assert len(set(ports)) == 3
    base = f"rtsp://127.0.0.1:{rtsp}"
    m.MEDIAMTX_API = f"http://127.0.0.1:{api}"
    cams = list(m.MATCH_CAMERAS[:args.inputs])
    config = folder / "media.yml"
    config.write_text(json.dumps(dict(logLevel="warn", api=True, apiAddress=f"127.0.0.1:{api}",
        rtspAddress=f"127.0.0.1:{rtsp}", rtspTransports=["tcp"], rtmp=True, rtmpAddress=f"127.0.0.1:{rtmp}",
        hls=False, webrtc=False, srt=False, moq=False, paths={c: {} for c in cams + ["aligned", "program", "monitor"]})))
    size = "1280x720" if args.height == 720 else "1920x1080"
    server = sp.Popen([m.MEDIAMTX_BIN, str(config)], cwd=folder)
    sources, done, seen = {}, threading.Event(), []
    monitor = m.sync_monitor = type(m.sync_monitor)(base, m._recovery.generations)
    try:
        time.sleep(.5)
        assert server.poll() is None
        m._mediamtx_proc = server
        m.MATCH_CAMERAS = type(m.MATCH_CAMERAS)(cams)
        m.RTMP_BASE, m.RTSP_BASE = f"rtmp://127.0.0.1:{rtmp}", base
        m.ZMQ_ADDRESS = "tcp://127.0.0.1:" + str(free_port())
        m.PROGRAM_SETTING, m.CAMERA_SETTING = folder / "program.json", folder / "cameras.json"
        m.FRAME_PATH, m.SCOREBOARD_PATH = folder / "overlay.png", str(folder / "scoreboard.txt")
        Path(m.SCOREBOARD_PATH).write_text("")
        m._mix[cams[0]]["on"] = True
        m._profile = f"{args.height}p"
        for i, cam in enumerate(cams):
            sources[cam] = camera(i, base, size, late_ms=120 * i)   # cameras with different delays
            ok, text = m.set_camera_info(cam, shot_role="tactical", shot_policy=dict(selection="auto"))
            assert ok, text
        def poll():
            while not done.wait(1):
                m._camera_status = m._paths()
                m._observe_inputs()
        threading.Thread(target=poll, daemon=True).start()
        wait(lambda: all(m._camera_status.get(c) for c in cams), 15, "cameras did not arrive")
        assert m.switch_camera(cams[0])[0]
        def viewer():   # a regular cut replaces the publisher: connect again
            while not done.is_set():
                try:
                    receive_changes(base + "/program", done, seen)
                except Exception:
                    pass
                done.wait(.2)
        threading.Thread(target=viewer, daemon=True).start()
        wait(lambda: seen, 15, "no program picture")
        regular = cuts(cams, 3, seen)
        print("Regular cuts, request to viewer (ms):", [round(t) for t in regular], flush=True)

        m.fast_action(True)
        wait(lambda: m.production_status()["attached"], 40, "fast program did not go on the program")
        engine = monitor.switcher
        wait(lambda: all(engine.ready.get(c) for c in cams), 10, "not every camera ready")
        time.sleep(2)
        fast = cuts(cams, args.cuts, seen, interval=.7)
        status = m.production_status()
        assert status["attached"] and status["mode"] == "fast" and status["cuts"] >= args.cuts, status
        print("Fast cuts, request to viewer (ms): p95", round(p95(fast)), "worst", round(max(fast)),
              "· inside the switcher p95", round(p95(engine.cut_ms)), flush=True)
        print("Picture age behind the newest, per camera (ms):", status["error_ms"])
        print("While cutting: video holds", status["underruns"], "· sound fills", status["audio_gaps"], "of", status["frames"], "frames")
        assert status["underruns"] <= 2 and status["audio_gaps"] <= 5, status
        assert p95(engine.cut_ms) < 120 and p95(fast) < 1000, (fast, list(engine.cut_ms))

        # A camera that is not on air drops out and comes back: the program never notices.
        lost = cams[-1]
        assert m.switch_camera(cams[0])[0]
        frames = engine.frames
        stop(sources[lost])
        wait(lambda: not engine.ready.get(lost), 5, f"{lost} still counted as ready")
        time.sleep(1)
        assert m.production_status()["attached"] and not engine.done.is_set() and engine.frames > frames
        sources[lost] = camera(cams.index(lost), base, size)
        wait(lambda: engine.ready.get(lost), 20, f"{lost} did not come back")
        back = cuts(cams[:1] + [lost], 2, seen)
        print(f"{lost} dropped out and came back; cut to it after its return (ms):", round(back[0]), flush=True)
        assert m.production_status()["attached"]

        # The camera on air (also the sound camera) drops out: the picture holds, a cut gets away.
        assert m.switch_camera(cams[0])[0]
        time.sleep(1)
        stop(sources[cams[0]])
        wait(lambda: m.production_status().get("lost"), 5, "loss of the camera on air not reported")
        assert not engine.done.is_set()
        ok, reason = m.switch_camera(cams[1])
        assert ok and m.production_status()["attached"] and engine.current == cams[1], (reason, m.production_status())
        print("Camera on air dropped out: program kept running, cut away worked", flush=True)
        sources[cams[0]] = camera(0, base, size)
        wait(lambda: engine.ready.get(cams[0]), 20, "cam1 did not come back")
        wait(lambda: m.camera_readiness()[cams[0]]["eligible"] and m.camera_readiness()[cams[1]]["eligible"], 30,
             f"cameras not ready for Auto {m.camera_readiness()}")

        check_auto(cams, folder)
        print("Operator override and disarm passed")
        final = m.production_status()
        print("Totals:", {k: final[k] for k in ("frames", "cuts", "underruns", "audio_gaps")})

        m.fast_action(False)
        assert not m.production_status()["attached"] and m.get_active_camera()
        print("Fast cuts off: regular program on", m.get_active_camera())
    finally:
        done.set()
        m._fast = False
        if m._relay_proc:
            m._kill_process(m._relay_proc)
        if monitor.switcher:
            monitor.switcher.stop()
        monitor.stop(wait=True)
        for process in sources.values():
            if process.poll() is None:
                stop(process)
        stop(server)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--inputs", type=int, choices=(2, 3, 4), default=3)
    parser.add_argument("--height", type=int, choices=(720, 1080), default=720)
    parser.add_argument("--cuts", type=int, default=20)
    with tempfile.TemporaryDirectory() as tmp:
        run(parser.parse_args(), Path(tmp))
