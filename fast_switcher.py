"""Cuts at the next frame, between cameras that all move: one local, continuous program feed.

Every camera is decoded all the time. The common clock is this computer's: a frame's place in
time is when it arrived here (its own timestamp plus the smallest delay seen for that camera,
so network jitter does not shake the picture). No calibration and no reference camera: a
camera that drops out is simply not available until it is back. Cameras differ by their own
encoding and network delay, typically 0.1 to 0.3 s; a cut can jump by that much.

The sound comes from one camera (monitor.reference) and stays on it through every cut.
"""
import time

from aligned_switcher import FPS, SAMPLES, Publisher, Switcher, audio_slice

HOLD_S = 0.25          # a camera without a picture newer than this is not ready
CLOCK_DRIFT = 0.0002   # per frame: how fast a camera's delay estimate may follow a slower link
AUDIO_STEP = 0.04      # the sound keeps its own steady clock until it is this far off the picture
START_S = 12


class FastSwitcher(Switcher):
    arrival = True

    def __init__(self, monitor, path, width, height, delay=.2, publisher=Publisher, frames_path=None,
                 current=None, cameras=()):
        super().__init__(monitor, path, width, height, delay, publisher, frames_path)
        self.current = current or self.reference
        self.cameras = tuple(cameras)
        self.offsets = {}          # camera -> seconds from its timestamps to this computer's clock
        self.audio_offset = None
        self.lost = 0              # frames in a row without a picture from the camera on air

    def ingest(self, cam, token, stamp, picture, arrived=None):
        if self.done.is_set() or arrived is None:
            return
        if abs(picture.width / picture.height - 16/9) > .035:
            return  # do not silently stretch portrait or square sources
        frame = picture.reformat(width=self.size[0], height=self.size[1], format='yuv420p')
        with self.lock:
            raw = arrived - stamp
            if token != self.tokens.get(cam):
                self.video[cam] = type(self.audio)(maxlen=45)
                self.tokens[cam] = token
                self.offsets[cam] = raw
                if cam == self.reference:
                    self.audio.clear()
                    self.audio_offset = None
            else:
                # The earliest arrival is the camera's true delay; later ones are jitter.
                self.offsets[cam] = min(self.offsets[cam] + CLOCK_DRIFT, raw)
            self.video[cam].append((stamp + self.offsets[cam], frame, time.monotonic()))

    def sound(self, pts, samples):
        with self.lock:
            offset = self.offsets.get(self.reference)
            if offset is None:
                return
            if self.audio_offset is None or abs(self.audio_offset - offset) > AUDIO_STEP:
                self.audio_offset = offset
            position = pts + round(self.audio_offset * 48000)
        super().sound(position, samples)

    def set_sound(self, cam):
        """Another camera supplies the sound from now on."""
        with self.lock:
            if cam != self.reference:
                self.reference = cam
                self.audio.clear()
                self.audio_offset = None

    def status(self):
        with self.lock:
            return dict(super().status(), mode="fast", lost=self.lost >= FPS)

    def _select(self, rows, target):
        """The newest picture of every camera that is not ahead of target. rows is unused: no
        camera needs a measured clock here."""
        choices, self.errors = {}, {}
        for cam, ring in self.video.items():
            image = stamp = None
            for item in reversed(ring):
                if item[0] <= target + .5 / FPS:
                    stamp, image = item[0], item[1]
                    break
            if image is None:
                continue
            self.errors[cam] = round((target - stamp) * 1000, 1)
            if target - stamp <= HOLD_S:
                choices[cam] = image
        self.ready = {cam: cam in choices for cam in set(self.cameras) | set(self.video)}
        return choices

    def _produce(self):
        deadline = time.monotonic() + START_S
        while not self.done.wait(.05):
            with self.lock:
                choices = self._select(None, time.monotonic() - self.delay)
                if choices and self.current not in choices:
                    self.current = next(iter(choices))  # the wanted camera is not there: any picture
                if choices:
                    break
            if time.monotonic() > deadline:
                raise RuntimeError("No camera sends a 16:9 picture")
        else:
            return
        out = self.publisher(self.path, *self.size)
        start = time.monotonic()
        last_frame = None
        lead = getattr(out, "audio_lead", 0)
        try:
            for index in range(lead):
                with self.lock:
                    pcm, _ = audio_slice(self.audio, round((start - self.delay) * 48000) + index * SAMPLES)
                out.write_audio(index, pcm)
            while not self.done.is_set():
                tick = self.frames
                due = start + tick / FPS
                if self.done.wait(max(0, due - time.monotonic())):
                    return
                if time.monotonic() - due > .5:
                    raise RuntimeError('Encoder cannot maintain real time')
                target = due - self.delay
                with self.lock:
                    choices = self._select(None, target)
                    ticket = self.pending
                    selected = self.current
                    if ticket:
                        dest = ticket['cam']
                        if dest in choices and time.monotonic() < ticket['deadline'] and ticket['guard']():
                            selected = dest
                        else:
                            ticket['event'].set()
                            self.pending = ticket = None
                    image = choices.get(selected)
                    if image is None:
                        # The camera on air lost its picture: hold the last one; the operator
                        # (or the director) cuts away. The program itself never stops for it.
                        self.underruns += 1
                        self.lost += 1
                        image = last_frame
                    else:
                        self.lost = 0
                    pcm, filled = audio_slice(self.audio, round(target * 48000) + lead * SAMPLES)
                    if filled < SAMPLES:
                        self.audio_gaps += 1
                if image is None:
                    raise RuntimeError("No picture for the fast program")
                out.write(tick, image, pcm)
                last_frame = image
                with self.lock:
                    self.sample = tick, due, {c: self.tokens[c] for c in choices}, choices
                    self.frames += 1
                    if ticket:
                        self.current = selected
                        self.cuts += 1
                        self.cut_ms.append(round((time.monotonic() - ticket['began']) * 1000, 2))
                        ticket['ok'] = True
                        self.pending = None
                        ticket['event'].set()
        finally:
            out.close()
