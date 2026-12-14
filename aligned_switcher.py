"""One local, continuous H.264/AAC publisher on the calibrated reference timeline."""
from collections import deque
from fractions import Fraction
import logging
import uuid
import aligned_frames
import math
import threading
import time

FPS = 30
SAMPLES = 48000 // FPS
TOLERANCE = .5 / FPS + .0006  # allow millisecond PTS rounding
log = logging.getLogger(__name__)


def local_time(match, row):
    rate = (row.get("drift_ppm") or 0) / 1e6
    anchor = row.get("anchor_s", 0)
    return anchor + (match - anchor - row.get("correction_ms", 0) / 1000) / (1 + rate)


def audio_slice(chunks, start):
    """Stereo s16, exactly one program frame. Fill gaps but never concatenate across them."""
    out = bytearray(SAMPLES * 4)
    end, written = start + SAMPLES, 0
    for pos, pcm in chunks:
        a, b = max(pos, start), min(end, pos + len(pcm)//4)
        if b > a:
            out[(a-start)*4:(b-start)*4] = pcm[(a-pos)*4:(b-pos)*4]
            written += b-a
    return bytes(out), min(written, SAMPLES)


class Publisher:
    def __init__(self, path, width, height):
        import av
        self.out = av.open(path, 'w', format='flv', options={'flush_packets': '1'})
        self.video = self.out.add_stream('libx264', rate=FPS)
        self.video.width, self.video.height, self.video.pix_fmt = width, height, 'yuv420p'
        self.video.options = {'preset': 'ultrafast', 'tune': 'zerolatency', 'crf': '18', 'g': '30', 'bf': '0'}
        self.video.thread_count = 4
        self.audio = self.out.add_stream('aac', rate=48000)
        self.audio.layout = 'stereo'
        self.audio.bit_rate = 160000

    # Encode two buffered audio blocks ahead. The AAC encoder needs look-ahead
    # before the mux can release a picture with the same timestamp.
    audio_lead = 2

    def write_audio(self, tick, pcm):
        import av
        audio = av.AudioFrame(format='s16', layout='stereo', samples=SAMPLES)
        audio.sample_rate = 48000
        audio.pts, audio.time_base = tick * SAMPLES, Fraction(1, 48000)
        audio.planes[0].update(pcm)
        for packet in self.audio.encode(audio):
            self.out.mux(packet)

    def write(self, tick, picture, pcm):
        picture.pts, picture.time_base = tick, Fraction(1, FPS)
        picture.pict_type = 0
        self.write_audio(tick + self.audio_lead, pcm)
        for packet in self.video.encode(picture):
            self.out.mux(packet)

    def close(self):
        try:
            for stream in (self.video, self.audio):
                for packet in stream.encode():
                    self.out.mux(packet)
        finally:
            self.out.close()


class Switcher:
    def __init__(self, monitor, path, width, height, delay=.75, publisher=Publisher, frames_path=None):
        self.session = uuid.uuid4().hex
        self.sample = None
        self.frames_path = frames_path
        self.monitor, self.path, self.size = monitor, path, (width, height)
        self.delay, self.publisher = math.ceil(delay * FPS) / FPS, publisher
        self.reference = self.current = monitor.reference
        self.lock = threading.RLock()
        self.done = threading.Event()
        self.video, self.tokens, self.last = {}, {}, {}
        self.audio = deque(maxlen=200)
        self.ready, self.errors = {}, {}
        self.pending = None
        self.frames = self.underruns = self.audio_gaps = self.cuts = 0
        self.cut_ms = deque(maxlen=512)
        self.problem = ''
        self.thread = threading.Thread(target=self._run, name='aligned-output', daemon=True)

    def ingest(self, cam, token, stamp, picture, arrived=None):
        if self.done.is_set():
            return
        if abs(picture.width / picture.height - 16/9) > .035:
            return  # do not silently stretch portrait or square sources
        frame = picture.reformat(width=self.size[0], height=self.size[1], format='yuv420p')
        with self.lock:
            if token != self.tokens.get(cam):
                self.last.pop(cam, None)
                self.video[cam] = deque(maxlen=104)
                self.tokens[cam] = token
                if cam == self.reference:
                    self.audio.clear()
            ring = self.video[cam]
            if ring and stamp - ring[-1][0] < .016:
                return
            ring.append((stamp, frame, time.monotonic()))
            while ring and ring[0][0] < stamp - 3:
                ring.popleft()

    def sound(self, pts, samples):
        with self.lock:
            if self.audio:
                last, previous = self.audio[-1]
                end = last + len(previous)//4
                if abs(pts-end) <= 48:  # remove sub-millisecond rescale gaps between adjacent blocks
                    pts = end
            self.audio.append((pts, samples))

    def status(self):
        with self.lock:
            return dict(running=not self.done.is_set(), current=self.current, reference=self.reference,
                        delay_ms=round(self.delay*1000), resolution=list(self.size), frames=self.frames,
                        cuts=self.cuts, underruns=self.underruns, audio_gaps=self.audio_gaps,
                        problem=self.problem, ready=dict(self.ready), error_ms=dict(self.errors),
                        last_cut_ms=self.cut_ms[-1] if self.cut_ms else None)

    def stop(self):
        self.done.set()
        if self.thread.is_alive():
            self.thread.join(timeout=5)

    def take(self, cam, guard, ttl=.25):
        with self.lock:
            if self.done.is_set() or not self.ready.get(cam) or self.pending:
                return False, "Angle is not aligned or a cut is pending"
            if cam == self.current:
                return True, "Already selected"
            event = threading.Event()
            began = time.monotonic()
            ticket = dict(cam=cam, token=self.tokens[cam], guard=guard, began=began, deadline=began+ttl,
                          event=event, ok=False)
            self.pending = ticket
        event.wait(ttl + .5)
        with self.lock:
            if self.pending is ticket:
                self.pending = None
            return (True, "Aligned cut") if ticket["ok"] else (False, "Aligned cut expired or cancelled")

    def _select(self, rows, target):
        choices = {}
        self.errors = {}
        for cam, row in rows.items():
            token = self.tokens.get(cam)
            if (not token or row.get("state") not in ("measured", "reference")
                    or row.get("clock_id") != token):
                continue
            t = local_time(target, row)
            ring = self.video[cam]
            stamp, image, _ = min(ring, key=lambda v: abs(v[0]-t))
            error = stamp - t
            self.errors[cam] = round(error*1000, 2)
            # A 25 fps camera has a picture every 40 ms: the nearest one may be half of that away.
            spacing = (ring[-1][0]-ring[0][0]) / (len(ring)-1) if len(ring) > 1 else 0
            if abs(error) <= max(TOLERANCE, min(spacing, .05)/2 + .0006) and stamp >= self.last.get(cam, -1e20):
                choices[cam] = image
                self.last[cam] = stamp
        self.ready = {cam: cam in choices for cam in rows}
        return choices

    def _run(self):
        writer = None
        if self.frames_path:
            writer = threading.Thread(target=aligned_frames.publish, args=(self, self.frames_path), daemon=True)
            writer.start()
        try:
            self._produce()
        except Exception as exc:
            self.problem = str(exc)[:180]
            log.warning("Aligned output stopped: %s", self.problem)
        finally:
            self.done.set()
            with self.lock:
                if self.pending:
                    self.pending['event'].set()
                    self.pending = None
                self.ready.clear()
                self.video.clear()
                self.sample = None
                self.audio.clear()
            if writer:
                writer.join(2)

    def _produce(self):
        deadline = time.monotonic() + 12
        while not self.done.wait(.05):
            rows = self.monitor.status().get('cameras', {})
            with self.lock:
                ring = self.video.get(self.reference)
                # During decoder catch-up, media time can advance faster than wall time.
                # Wait until a full buffer has arrived at approximately real-time speed.
                if ring and ring[-1][0]-ring[0][0] >= self.delay + .25:
                    first = min(ring, key=lambda x: abs(x[0] - (ring[-1][0] - self.delay)))
                    elapsed = ring[-1][2] - first[2]
                    if abs(elapsed - self.delay) > .2:
                        if time.monotonic() > deadline:
                            raise RuntimeError("Reference input is not keeping real time")
                        continue
                    origin = first[0]
                    choices = self._select(rows, origin)
                    if self.reference in choices and len(choices) >= 2:
                        ref_token = self.tokens[self.reference]
                        break
            if time.monotonic() > deadline:
                raise RuntimeError("Need two calibrated 16:9 feeds with enough buffered video")
        else:
            return
        out = self.publisher(self.path, *self.size)
        start = time.monotonic()
        last_frame = None
        missed = 0
        lead = getattr(out, "audio_lead", 0)
        try:
            for index in range(lead):
                with self.lock:
                    pcm, filled = audio_slice(self.audio, round(origin * 48000) + index*SAMPLES)
                    self.audio_gaps += filled < SAMPLES
                out.write_audio(index, pcm)
            while not self.done.is_set():
                tick = self.frames
                due = start + tick / FPS
                if self.done.wait(max(0, due-time.monotonic())):
                    return
                if time.monotonic() - due > .5:
                    raise RuntimeError('Encoder cannot maintain real time')
                if tick % 5 == 0:
                    rows = self.monitor.status().get('cameras', {})
                target = origin + tick / FPS
                with self.lock:
                    if self.tokens.get(self.reference) != ref_token or rows.get(self.reference, {}).get('state') != 'reference':
                        raise RuntimeError('Reference changed. Recalibrate before restarting.')
                    choices = self._select(rows, target)
                    ticket = self.pending
                    selected = self.current
                    if ticket:
                        dest = ticket['cam']
                        if (dest in choices and self.tokens.get(dest) == ticket['token']
                                and time.monotonic() < ticket['deadline'] and ticket['guard']()):
                            selected = dest
                        else:
                            ticket['event'].set()
                            self.pending = ticket = None
                    image = choices.get(selected)
                    if image is None:
                        self.underruns += 1
                        missed += 1
                        if missed > 15 or last_frame is None:
                            raise RuntimeError("No timely frame for the selected camera")
                        image = last_frame
                    else:
                        missed = 0
                    pcm, filled = audio_slice(self.audio, round(target * 48000) + lead*SAMPLES)
                    if filled < SAMPLES:
                        self.audio_gaps += 1
                out.write(tick, image, pcm)
                last_frame = image
                with self.lock:
                    self.sample = tick, due, {c: rows[c]["clock_id"] for c in choices}, choices
                    self.frames += 1
                    if ticket:
                        self.current = selected
                        self.cuts += 1
                        self.cut_ms.append(round((time.monotonic()-ticket['began'])*1000, 2))
                        ticket['ok'] = True
                        self.pending = None
                        ticket['event'].set()
        finally:
            out.close()
