"""AI Director worker: watches the match cameras and rates them (separate process).

Runs in its own Python environment (ai-venv: torch + ultralytics) so the GPU work can
never disturb the broadcast app. Started and stopped by ai_director.py.

Per camera an ffmpeg reader keeps only the newest frame (decoded on the NVIDIA card when
possible). The main loop analyses all cameras with a fresh frame together:
  - players: stock YOLO26s, class "person"
  - ball: box2boxcam-ball-v1.0 (YOLO26s fine-tuned for small balls on amateur pitches)
and director_scoring.rate() turns that into a score. Output (atomic writes):
  <out>/state.json    scores and details for every camera
  <out>/<cam>.jpg     annotated thumbnail, about once per second
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

cv2.setNumThreads(2)   # the machine also decodes and encodes video: no OpenCV thread storm

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aligned_frames
import play_state
import director_scoring as ds  # noqa: E402
import pitch_map as pm  # noqa: E402

W, H = 1280, 720            # analysis frame size (16:9, letterboxed if needed)
THUMB_W = 640
THUMB_EVERY_S = 1.0
ALIGNED_RETURN_S = 3.0      # own decoders start again this long after the synchronised program ended


class Reader(threading.Thread):
    """ffmpeg -> raw BGR frames at the analysis rate; keeps only the newest one."""

    def __init__(self, cam, url, fps, hwaccel):
        super().__init__(daemon=True)
        self.cam, self.url, self.fps, self.hwaccel = cam, url, fps, hwaccel
        self.frame, self.frame_t, self.online = None, 0.0, False
        self.picture, self.picture_t, self.grey = ds.Picture(), 0.0, None
        self.error = ""
        self.lock = threading.Lock()
        self.proc = None
        self.stopped = False
        self.wanted = threading.Event()   # cleared while the synchronised program supplies the pictures
        self.wanted.set()

    def command(self, hw):
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error"]
        if hw:
            # Decode AND scale on the GPU: a 4K phone stream then costs ~35 % of a core, not ~130 %.
            cmd += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
            scale = (f"scale_cuda={W}:{H}:force_original_aspect_ratio=decrease:format=nv12,"
                     f"hwdownload,format=nv12")
        else:
            scale = f"scale={W}:{H}:force_original_aspect_ratio=decrease"
        cmd += ["-rtsp_transport", "tcp", "-timeout", "5000000", "-i", self.url, "-an",
                "-vf", f"fps={self.fps},{scale},pad={W}:{H}:(ow-iw)/2:(oh-ih)/2",
                "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
        return cmd

    def run(self):
        hw = self.hwaccel
        size = W * H * 3
        while not self.stopped:
            if not self.wanted.wait(0.5):
                continue
            started = time.monotonic()
            self.proc = subprocess.Popen(self.command(hw), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            got = 0
            while not self.stopped and self.wanted.is_set():
                buf = self.proc.stdout.read(size)
                if len(buf) < size:
                    break
                got += 1
                frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
                now = time.time()
                # Sharpness / exposure / freeze here, not in the main loop (OpenCV releases the GIL).
                if now - self.picture_t >= PICTURE_EVERY_S:
                    picture, self.grey = picture_metrics(frame, self.grey)
                    self.picture_t = now
                else:
                    picture = None
                with self.lock:
                    self.frame, self.frame_t, self.online = frame, now, True
                    if picture is not None:
                        self.picture = picture
            # Kill first: reading the error text of a decoder that still runs would never return.
            self.proc.kill()
            err = self.proc.stderr.read().decode(errors="replace").strip()[-300:] if self.proc.stderr else ""
            self.proc.wait()
            for pipe in (self.proc.stdout, self.proc.stderr):
                pipe.close()
            paused = not self.wanted.is_set()
            with self.lock:
                self.frame, self.online = None, False
                self.error = "" if paused else err
                self.picture, self.grey = ds.Picture(), None
            if self.stopped:
                break
            if paused:
                continue
            if got == 0 and hw and time.monotonic() - started < 10:
                hw = False  # NVDEC refused this stream: software decoding from now on
                continue
            time.sleep(2.0)  # camera offline: try again

    def latest(self):
        with self.lock:
            return self.frame, self.frame_t, self.online

    def latest_picture(self):
        with self.lock:
            return self.picture

    def pause(self):
        """Stop decoding this camera (its pictures come from the synchronised program)."""
        if self.wanted.is_set():
            self.wanted.clear()
            proc = self.proc
            if proc and proc.poll() is None:
                proc.kill()

    def resume(self):
        self.wanted.set()

    def stop(self):
        self.stopped = True
        self.wanted.set()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


def picture_metrics(frame, previous):
    small = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA)
    grey = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(grey, cv2.CV_64F).var())
    bright = float(grey.mean())
    clipped = float(((grey <= 3) | (grey >= 252)).mean())
    change = float(np.abs(grey.astype(np.int16) - previous.astype(np.int16)).mean()) if previous is not None else 10.0
    return ds.Picture(sharpness=sharp, brightness=bright, clipped=clipped, change=change), grey


def detections(result, keep=None):
    out = []
    if result.boxes is None:
        return out
    for (x, y, w, h), conf, cls in zip(result.boxes.xywh.tolist(), result.boxes.conf.tolist(), result.boxes.cls.tolist()):
        if keep is None or int(cls) in keep:
            out.append(ds.Detection(x, y, w, h, conf))
    return out


def thumbnail(frame, persons, balls, info, fence=None, pmap=None, hint=None):
    """Players violet, ball yellow; with a field fence: fence cyan, ignored people/balls grey.
    With a pitch map: the pitch lines in green, the ball position from another camera as a
    dashed orange ring."""
    img = frame.copy()
    polygon = None if pmap else ds.fence_pixels(fence, W, H)
    area = pitch_area(pmap) if pmap else ds.area_of(polygon)
    if polygon:
        cv2.polylines(img, [np.array(polygon, np.int32)], True, (255, 255, 0), 2)
    if pmap:
        for line in pmap.lines(W, H):
            cv2.polylines(img, [np.array([(x * W, y * H) for x, y in line], np.int32)], False, (80, 220, 120), 2)
    if hint is not None:
        hb = hint[0]
        r = int(max(hb.w, hb.h) / 2) + 14
        for a in range(0, 360, 40):
            cv2.ellipse(img, (int(hb.x), int(hb.y)), (r, r), 0, a, a + 20, (0, 140, 255), 3)
    for p in ds.players(persons, H):
        colour, width = ((238, 104, 167), 2) if ds.on_pitch(area, p) else ((120, 120, 120), 1)
        cv2.rectangle(img, (int(p.x - p.w / 2), int(p.y - p.h / 2)), (int(p.x + p.w / 2), int(p.y + p.h / 2)), colour, width)
    for b in balls:
        if b.conf >= ds.BALL_CONF:
            r = int(max(b.w, b.h) / 2) + 10
            colour = (0, 255, 255) if ds.ball_on_pitch(area, b, H) else (120, 120, 120)
            cv2.circle(img, (int(b.x), int(b.y)), r, colour, 3)
    cv2.putText(img, f"{info['score']:.0f}", (20, 70), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (0, 0, 0), 9)
    cv2.putText(img, f"{info['score']:.0f}", (20, 70), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (255, 255, 255), 3)
    thumb = cv2.resize(img, (THUMB_W, int(THUMB_W * H / W)), interpolation=cv2.INTER_AREA)
    ok, jpg = cv2.imencode(".jpg", thumb, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return jpg.tobytes() if ok else None


class Fences:
    """Field fences per camera from a JSON file {cam: [[x, y], ...]} (relative), reloaded when
    it changes. broadcast-control writes only fixed cameras into it."""

    def __init__(self, path):
        self.path = Path(path) if path else None
        self.mtime = None
        self.data = {}

    def get(self, cam):
        if self.path is not None:
            try:
                mtime = self.path.stat().st_mtime
            except OSError:
                mtime = None
            if mtime != self.mtime:
                self.mtime = mtime
                try:
                    raw = json.loads(self.path.read_text()) if mtime is not None else {}
                    self.data = {c: [(float(x), float(y)) for x, y in pts] for c, pts in raw.items() if len(pts) >= 3}
                except (OSError, ValueError, TypeError):
                    self.data = {}
        return self.data.get(cam)


def pitch_area(pmap):
    """A mapped camera: people and balls count within 2 m of the pitch."""
    return lambda x, y: pmap.on_pitch(x, y, margin=2.0)


class PitchMaps:
    """Pitch maps per camera from <out>/pitch.json {"pitch": {...}, "cams": {cam: points}},
    written by broadcast-control for fixed cameras only; refitted when the file changes."""

    def __init__(self, path):
        self.path = Path(path) if path else None
        self.mtime = None
        self.maps = {}
        self.pitch = None
        self.revision, self.errors = None, {}

    def get(self, cam):
        self._reload()
        return self.maps.get(cam)

    def _reload(self):
        if self.path is None:
            return
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            mtime = None
        if mtime == self.mtime:
            return
        self.mtime, self.maps, self.pitch = mtime, {}, None
        self.revision, self.errors = None, {}
        if mtime is None:
            return
        try:
            raw = json.loads(self.path.read_text())
            self.revision = pm.revision(raw)
            self.pitch = pm.clean_pitch(raw.get("pitch") or {})
            for cam, points in (raw.get("cams") or {}).items():
                try:
                    self.maps[cam], info = pm.PitchMap.from_points(points, self.pitch)
                    self.errors[cam] = info["error_m"] if info["checked"] else None
                except (ValueError, KeyError, TypeError) as exc:
                    print(f"pitch map {cam}: {exc}", file=sys.stderr)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            print(f"pitch maps unreadable: {exc}", file=sys.stderr)


def ball_hint(pmap, ball):
    """Where the pitch ball is in this camera's picture: (Detection, age) or None."""
    if pmap is None or ball is None:
        return None
    q = pmap.to_image(ball["x"], ball["y"])
    scale = pmap.scale_at(ball["x"], ball["y"])
    if q is None or scale is None or not (0 <= q[0] <= W and 0 <= q[1] <= H):
        return None
    r = max(2.0, 0.11 * scale)               # a football is 22 cm across
    return ds.Detection(q[0], q[1] - r, 2 * r, 2 * r, ball["conf"]), ball["age"]


PERSON_CONF_MIN, BALL_CONF_MIN = 0.3, 0.15
STATUS_EVERY_S = 0.2                   # state.json for the dashboard: 5x per second is plenty
MAX_PLAYERS, MAX_BALLS = 50, 5        # detections kept per frame (Ultralytics default 300: costly post-processing)
PICTURE_EVERY_S = 0.2                  # sharpness / exposure / freeze measured 5x per second is plenty
PERSON_SIZE, BALL_SIZE = (544, 960), (736, 1280)   # input h, w for 16:9 frames (TensorRT engines: exactly these)


def load_model(YOLO, models, name, size, device):
    """The TensorRT engine (models/<name>.engine, built by scripts/setup-ai-director.sh
    --tensorrt) when it exists and works on this GPU, else the PyTorch model.
    MCC_AI_TENSORRT=0 forces PyTorch."""
    engine = models / f"{name}.engine"
    if device == 0 and engine.exists() and os.environ.get("MCC_AI_TENSORRT", "1") != "0":
        try:
            model = YOLO(str(engine), task="detect")
            model.predict([np.zeros((H, W, 3), np.uint8)], imgsz=size, device=device, verbose=False)
            return model, "TensorRT"
        except Exception as exc:  # built for another GPU / TensorRT version: fall back
            print(f"{engine.name} not usable ({exc}); using PyTorch", file=sys.stderr)
    return YOLO(str(models / f"{name}.pt")), "PyTorch"


def to_detections(boxes):
    return [ds.Detection(x, y, w, h, conf) for x, y, w, h, conf in boxes]


class DirectDetector:
    """TensorRT engines called directly (trt_runner.py): letterbox, inference and box
    conversion on the GPU, no Ultralytics in the frame loop."""

    def __init__(self, models, device):
        import trt_runner
        self.tr = trt_runner
        self.person = trt_runner.EngineRunner(str(models / "yolo26s.engine"), PERSON_SIZE, device)
        self.ball = trt_runner.EngineRunner(str(models / "box2boxcam-ball-v1.0.engine"), BALL_SIZE, device)
        self.device, self.buffer = device, None
        self.name = "TensorRT direct"
        frames = [np.zeros((H, W, 3), np.uint8)]          # warm-up: CUDA kernels, TensorRT tactics
        for _ in range(2):
            self.detect(frames, [0])

    def detect(self, frames, need):
        """-> (players per needed frame, balls per frame). Both engines run at the same time."""
        import torch
        gpu, self.buffer = self.tr.upload(frames, self.device, self.buffer)
        people_job = self.person.submit(gpu[torch.tensor(need, device=gpu.device)]) if need else None
        ball_job = self.ball.submit(gpu)
        balls = self.ball.collect(ball_job, BALL_CONF_MIN, None, MAX_BALLS)
        people = self.person.collect(people_job, PERSON_CONF_MIN, {0}, MAX_PLAYERS)
        return [to_detections(p) for p in people], [to_detections(b) for b in balls]


class UltralyticsDetector:
    """Fallback: Ultralytics predictors (PyTorch, or TensorRT engines without the NMS-free head)."""

    def __init__(self, models, device):
        from ultralytics import YOLO
        self.person, pe = load_model(YOLO, models, "yolo26s", PERSON_SIZE, device)
        self.ball, be = load_model(YOLO, models, "box2boxcam-ball-v1.0", BALL_SIZE, device)
        self.name = pe if pe == be else f"{pe} + {be}"
        self.p_kw = dict(quantize=16) if pe == "PyTorch" and device == 0 else {}
        self.b_kw = dict(quantize=16) if be == "PyTorch" and device == 0 else {}
        self.device = device
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="players")

    def detect(self, frames, need):
        run_people = (lambda: self.person.predict([frames[i] for i in need], imgsz=PERSON_SIZE, classes=[0],
                                                  conf=PERSON_CONF_MIN, max_det=MAX_PLAYERS, device=self.device,
                                                  verbose=False, **self.p_kw)) if need else (lambda: [])
        people_job = self.pool.submit(run_people)     # in parallel with the ball model
        balls = self.ball.predict(frames, imgsz=BALL_SIZE, conf=BALL_CONF_MIN, max_det=MAX_BALLS, device=self.device,
                                  verbose=False, **self.b_kw)
        return [detections(pr, keep={0}) for pr in people_job.result()], [detections(br) for br in balls]


def make_detector(models, device):
    """Direct TensorRT when the engines have the NMS-free head (MCC_AI_DIRECT=0 disables it),
    else Ultralytics (TensorRT or PyTorch)."""
    if device == 0 and os.environ.get("MCC_AI_TENSORRT", "1") != "0" and os.environ.get("MCC_AI_DIRECT", "1") != "0":
        try:
            return DirectDetector(models, device)
        except Exception as exc:  # old engine, other GPU, missing tensorrt ...
            print(f"direct TensorRT not available ({exc}); using Ultralytics", file=sys.stderr)
    return UltralyticsDetector(models, device)


class Thumbnails(threading.Thread):
    """Annotated thumbnails are drawn and written off the frame loop (newest per camera wins)."""

    def __init__(self, out):
        super().__init__(daemon=True, name="thumbnails")
        self.out, self.jobs, self.cond = out, {}, threading.Condition()

    def put(self, cam, *args):
        with self.cond:
            self.jobs[cam] = args
            self.cond.notify()

    def run(self):
        while True:
            with self.cond:
                while not self.jobs:
                    self.cond.wait()
                cam, args = self.jobs.popitem()
            try:
                jpg = thumbnail(*args)
                if jpg:
                    write_atomic(self.out / f"{cam}.jpg", jpg)
            except Exception as exc:  # a drawing problem must not stop the analysis
                print(f"thumbnail {cam}: {exc}", file=sys.stderr)


def write_atomic(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aligned", default="")
    ap.add_argument("--cams", default="cam1,cam2,cam3,cam4")
    ap.add_argument("--rtsp", default="rtsp://127.0.0.1:8554")
    ap.add_argument("--fps", type=float, default=5.0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--models", required=True)
    ap.add_argument("--no-hwaccel", action="store_true")
    ap.add_argument("--fences", default="", help="JSON file with field fences per camera")
    ap.add_argument("--pitch", default="", help="JSON file with pitch maps per camera")
    args = ap.parse_args()

    out = Path(args.out)
    from tactical_feed import Feed
    tactics = Feed(out, args.fps)
    out.mkdir(parents=True, exist_ok=True)
    cams = [c for c in args.cams.split(",") if c]
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    def status(**extra):
        write_atomic(out / "state.json", json.dumps({"updated": time.time(), "pid": os.getpid(), **extra}).encode())

    status(phase="loading", cams={})
    import torch
    device = 0 if torch.cuda.is_available() else "cpu"
    gpu = torch.cuda.get_device_name(0) if device == 0 else "CPU (no CUDA: slow)"
    detector = make_detector(Path(args.models), device)
    engine = detector.name
    thumbs = Thumbnails(out)
    thumbs.start()

    readers = {c: Reader(c, f"{args.rtsp}/{c}", args.fps, not args.no_hwaccel) for c in cams}
    for r in readers.values():
        r.start()
    states = {c: ds.CameraState() for c in cams}
    last_seen = {c: 0.0 for c in cams}
    results = {}
    thumbs_t = {c: 0.0 for c in cams}
    recommender = ds.Recommender()
    fences = Fences(args.fences)
    pitch_maps = PitchMaps(args.pitch)
    pitch_ball = pm.PitchBall()
    pitch_players = {}
    period = 1.0 / args.fps
    person_period = period * (2 if args.fps > 10 else 1)
    person_cache, person_t = {}, {}
    loop_times = []
    status_t = 0.0

    tracker, play, group, revision = play_state.Play(), {}, None, None
    greys = {}
    aligned_at = None   # when the synchronised program last supplied pictures (monotonic)
    while not stop.is_set():
        t0 = time.time()
        batch = []
        sample = aligned_frames.read(args.aligned, known=group and (group['session'], group['tick']))
        meta, images = sample or (None, {})
        if meta and images is None:
            stop.wait(.02)
            continue
        for c in cams:
            pitch_maps.get(c)
        key = (meta and meta['session'], meta and meta['tokens'], pitch_maps.mtime)
        if key != revision:
            revision = key
            tracker, play, pitch_ball = play_state.Play(), {}, pm.PitchBall()
            greys.clear()
            pitch_players.clear()
            states = {c: ds.CameraState() for c in cams}
            results.clear()
            person_cache.clear()
            person_t.clear()
            last_seen = {c: 0. for c in cams}
        group = meta
        # With the synchronised program the pictures arrive decoded once, in the main process:
        # our own decoders rest. They return a few seconds after it ends, not on one late group.
        if meta:
            aligned_at = time.monotonic()
            for r in readers.values():
                r.pause()
        elif aligned_at is not None and time.monotonic() - aligned_at > ALIGNED_RETURN_S:
            aligned_at = None
            for r in readers.values():
                r.resume()
        for c, r in readers.items():
            if meta:
                frame = cv2.imdecode(np.frombuffer(images[c], np.uint8), cv2.IMREAD_COLOR) if c in images else None
                ft, online = t0 - (time.monotonic()-meta['mono']), frame is not None
            else:
                frame, ft, online = r.latest()
            if not online:
                results[c] = {"online": False, "error": r.error[-160:]}
                person_cache.pop(c, None)
                states[c] = ds.CameraState()
                continue
            if frame is not None and ft > last_seen[c]:
                last_seen[c] = ft
                batch.append((c, frame))
        if batch:
            frames = [f for _, f in batch]
            # Above 10 frames/s players are detected at half the rate (they move slower than the
            # ball; the ball model is the expensive one): the other frames reuse the last players.
            need = [i for i, (c, _) in enumerate(batch) if meta or t0 - person_t.get(c, 0.0) >= person_period - 0.5 * period]
            people, balls = detector.detect(frames, need)
            for i, persons in zip(need, people):
                c = batch[i][0]
                person_cache[c], person_t[c] = persons, t0
            now = time.time()
            rounds = []
            sightings = []
            for (c, frame), ball_dets in zip(batch, balls):
                persons = person_cache.get(c, [])
                # Pin the calibration selected before inference for the entire detection group.
                pmap = pitch_maps.maps.get(c)
                rounds.append((c, frame, persons, ball_dets, pmap))
                if pmap is None:
                    pitch_players.pop(c, None)
                    continue
                # Feet and ball (its lowest point) on the pitch, in metres.
                feet = [pmap.to_pitch(p.x, p.y + p.h / 2) for p in ds.players(persons, H)
                        if pmap.on_pitch(p.x, p.y + p.h / 2, margin=2.0)]
                pitch_players[c] = [[round(x, 1), round(y, 1)] for x, y in (f for f in feet if f)]
                good = [b for b in ball_dets if b.conf >= ds.BALL_CONF and pmap.on_pitch(b.x, b.y + b.h / 2, margin=3.0)]
                error = pitch_maps.errors.get(c)
                if meta and (error is None or error > 3):
                    continue
                for b in sorted(good, key=lambda d: -d.conf)[:4 if meta else 1]:
                    pos = pmap.to_pitch(b.x, b.y + b.h / 2)
                    if pos:
                        edge = min(b.x/W, 1-b.x/W, b.y/H, 1-b.y/H)
                        weight = (.65 if edge < .08 else 1) / (1 + error/6) if meta else 1
                        sightings.append((c, *pos, b.conf * weight))
            if meta:
                play = tracker.update(meta['tick']/30, sightings, [p for pts in pitch_players.values() for p in pts])
                ball_now = None
                if play['kind'] in ('single', 'measured'):
                    ball_now = dict(x=play['xy'][0], y=play['xy'][1], age=0,
                                    conf=play['confidence'], cam=play['contributors'][0])
            else:
                ball_now = pitch_ball.update(now, sightings)
            for c, frame, persons, ball_dets, pmap in rounds:
                if meta:
                    pic, greys[c] = picture_metrics(frame, greys.get(c))
                else:
                    pic = readers[c].latest_picture()
                fence = None if pmap else fences.get(c)
                hint = ball_hint(pmap, ball_now) if ball_now and ball_now["cam"] != c else None
                info = ds.rate(states[c], now, W, H, persons, ball_dets, pic, fence,
                               area=pitch_area(pmap) if pmap else None, ball_hint=hint)
                results[c] = {"online": True, "frame_t": last_seen[c], **info}
                if meta:
                    results[c]['map_error'] = pitch_maps.errors.get(c)
                if meta and pmap and play.get('forecast'):
                    points = [pmap.to_image(*play[k]) for k in ('xy', 'forecast')]
                    results[c]['framed'] = all(q and .07*W <= q[0] <= .93*W and .07*H <= q[1] <= .93*H for q in points)
                if now - thumbs_t[c] >= THUMB_EVERY_S:
                    thumbs.put(c, frame, persons, ball_dets, info, fence, pmap, hint if info["ball"]["from_pitch"] else None)
                    thumbs_t[c] = now
                results[c]["image_t"] = thumbs_t[c]
            tactics.offer(rounds, need, results, pitch_maps, meta, revision)
        scores = {c: r["score"] for c, r in results.items() if r.get("online")}
        recommended = recommender.update(time.time(), scores)
        loop_times.append(time.time() - t0)
        loop_times = loop_times[-50:]
        if time.time() - status_t < STATUS_EVERY_S:
            stop.wait(max(0.0, period - (time.time() - t0)))
            continue
        status_t = time.time()
        status(phase="running", gpu=gpu, engine=engine, fps=args.fps, recommended=recommended,
               busy=round(sum(loop_times) / len(loop_times) / period, 2), cams=results,
               aligned=group, play=play, geometry=pitch_maps.revision,
               pitch={"ball": (ball_now if batch else None) if group else pitch_ball.current(time.time()),
                      "players": {c: v for c, v in pitch_players.items() if results.get(c, {}).get("online")}})
        stop.wait(max(0.0, period - (time.time() - t0)))

    for r in readers.values():
        r.stop()
    status(phase="stopped", cams={})


if __name__ == "__main__":
    main()
