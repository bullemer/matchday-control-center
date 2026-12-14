"""PTS-preserving live and offline probes. No decoded pixels are retained."""
from collections import deque
from dataclasses import dataclass
from fractions import Fraction
import time
import uuid

from sync_clock import Board, Event


@dataclass(frozen=True)
class Frame:
    pts: int
    time_base: Fraction
    received_ns: int
    decoded_ns: int
    brightness: float


def frames(source, live=False, with_picture=False, audio=None):
    import av
    options = {"analyzeduration": "500000"} if live else {}
    if str(source).startswith("rtsp:"):
        options["rtsp_transport"] = "tcp"
    with av.open(str(source), options=options, timeout=(5, 4)) as container:
        video = container.streams.video[0]
        video.thread_count = 2
        arrivals = {}
        sound = container.streams.audio[0] if audio and container.streams.audio else None
        streams = [video]
        if sound:
            streams.append(sound)
            resample = av.AudioResampler(format="s16", layout="stereo", rate=48000)
        for packet in container.demux(*streams):
            received = time.monotonic_ns()
            if packet.stream == sound:
                for decoded_audio in packet.decode():
                    for chunk in resample.resample(decoded_audio):
                        if chunk.pts is not None:
                            audio(round(chunk.pts * chunk.time_base * 48000),
                                  bytes(chunk.planes[0])[:chunk.samples * 4])
                continue
            if packet.pts is not None:
                arrivals[packet.pts] = received
                if len(arrivals) > 128:
                    arrivals.pop(next(iter(arrivals)))
            for picture in packet.decode():
                decoded = time.monotonic_ns()
                if picture.pts is None or not picture.time_base:
                    raise ValueError("Missing video timestamp")
                arrived = arrivals.pop(picture.pts, received)
                # Reduce to a tiny monochrome plane, respecting row padding.
                plane = picture.reformat(width=48, height=30, format="gray").planes[0]
                pixels = bytes(plane)
                center = sum(sum(pixels[y*plane.line_size+16:y*plane.line_size+32]) for y in range(10, 20))
                frame = Frame(picture.pts, picture.time_base, arrived, decoded, center / 160)
                yield (frame, picture) if with_picture else frame


class Timeline:
    def __init__(self):
        self.clock_id = uuid.uuid4().hex
        self.runs = deque(maxlen=8)
        self.board = Board()
        self.latest = None
        self.sequence = 0
        self.resets = 0

    def push(self, frame):
        t = frame.pts * frame.time_base
        if self.latest:
            delta = t - self.latest.pts * self.latest.time_base
            if not 0 < delta <= 1 or frame.decoded_ns - self.latest.decoded_ns > 3_000_000_000:
                self.clock_id = uuid.uuid4().hex
                self.runs.clear()
                self.board = Board()
                self.resets += 1
                self.sequence = 0
        self.latest = frame
        self.sequence += 1
        run = self.board.push(Event(float(t), frame.received_ns / 1e9), frame.brightness)
        if run:
            self.runs.append(run)

    def metadata(self):
        f = self.latest
        if not f:
            return {}
        return dict(clock_id=self.clock_id, pts=f.pts, time_base=str(f.time_base), sequence=self.sequence, resets=self.resets,
                    received_ns=f.received_ns, decoded_ns=f.decoded_ns,
                    decode_ms=round((f.decoded_ns - f.received_ns) / 1e6, 2), runs=len(self.runs))
