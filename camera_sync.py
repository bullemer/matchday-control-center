"""Opt-in, read-only inspector. Never changes the program clock or camera settings."""
from itertools import combinations
import threading
import time

from frame_timeline import Timeline, frames
from sync_clock import PATTERN_MS, fit, paired

# The readers decode every chosen camera. Left running by mistake they cost CPU for the whole
# match: they stop after this long without a calibration board or a synchronised program.
IDLE_S = 30 * 60


class Monitor:
    def __init__(self, base, generations):
        self.base = base
        self.generations = generations
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.threads = []
        self.reference = None
        self.feeds = {}
        self.errors = {}
        self.switcher = None
        self.all_audio = False   # fast program: any camera may become the sound camera
        self.used = 0.0     # last start, detected board or synchronised program (monotonic)
        self.note = ""     # why the measurement ended by itself

    def start(self, cameras, reference, all_audio=False):
        with self.lock:
            if self.reference or any(t.is_alive() for t in self.threads):
                raise ValueError("Stop the current measurement and wait for readers to close")
            self.reference = reference
            self.all_audio = all_audio
            self.used, self.note = time.monotonic(), ""
            self.stop_event.clear()
            self.feeds = {cam: (None, Timeline()) for cam in cameras}
            self.errors.clear()
            self.threads = [threading.Thread(target=self._read, args=(cam,), daemon=True,
                                             name=f"timing-{cam}") for cam in cameras]
            for thread in self.threads:
                thread.start()

    def stop(self, wait=False):
        with self.lock:
            self.stop_event.set()
            self.reference = None
            self.feeds.clear()
            threads = self.threads[:]
        if wait:
            for thread in threads:
                thread.join(timeout=6)

    def expire(self, now=None):
        """Called regularly: ends a measurement nobody uses. True when it stopped one."""
        now = time.monotonic() if now is None else now
        switcher = self.switcher
        with self.lock:
            if not self.reference:
                return False
            if switcher and not switcher.done.is_set():
                self.used = now
            if now - self.used < IDLE_S:
                return False
        self.stop()
        with self.lock:
            self.note = f"Stopped after {IDLE_S // 60} minutes without use"
        return True

    def _read(self, cam):
        while not self.stop_event.is_set():
            generation = self.generations().get(cam)
            if generation is None:
                self.stop_event.wait(.5)
                continue
            timeline = Timeline()
            def sound(stamp, data):
                switcher = self.switcher
                if switcher and not switcher.done.is_set() and cam == switcher.reference:
                    switcher.sound(stamp, data)
            try:
                source = f"{self.base}/{cam}"
                for frame, picture in frames(source, live=True, with_picture=True,
                                             audio=sound if self.all_audio or cam == self.reference else None):
                    if self.stop_event.is_set() or self.generations().get(cam) != generation:
                        break
                    with self.lock:
                        if self.stop_event.is_set():
                            return
                        boards = len(timeline.runs)
                        timeline.push(frame)
                        if len(timeline.runs) != boards:
                            self.used = time.monotonic()
                        self.feeds[cam] = (generation, timeline)
                        self.errors.pop(cam, None)
                        switcher = self.switcher
                    if switcher and not switcher.done.is_set():
                        switcher.ingest(cam, timeline.clock_id, float(frame.pts * frame.time_base), picture,
                                        arrived=frame.received_ns / 1e9)
            except Exception:
                # A dropped RTSP socket must invalidate this clock, including on a transparent retry.
                with self.lock:
                    self.errors[cam] = "Reader interrupted. Retrying"
            finally:
                with self.lock:
                    if cam in self.feeds:
                        self.feeds[cam] = (None, Timeline())
            self.stop_event.wait(1)

    def status(self):
        with self.lock:
            ref = self.reference
            if not ref:
                return {"running": False, "note": self.note}
            generations = self.generations()
            now = time.monotonic()
            rows, runs = {}, {}
            for cam, (generation, timeline) in self.feeds.items():
                current = generations.get(cam)
                if current is None or generation != current or not timeline.latest:
                    rows[cam] = {"state": "offline" if current is None else "connecting",
                                 "error": self.errors.get(cam)}
                elif now - timeline.latest.decoded_ns / 1e9 > 3:
                    rows[cam] = {"state": "stalled"}
                else:
                    rows[cam] = dict(timeline.metadata(), generation=generation, state="learning")
                    runs[cam] = list(timeline.runs)
        for cam in runs:
            if cam == ref:
                rows[cam]["state"] = "reference"
            elif ref in runs:
                rows[cam].update(fit(paired(runs[cam], runs[ref]), now))
            else:
                rows[cam]["state"] = "waiting for reference"
        pairs = [{"a": a, "b": b, **fit(paired(runs[b], runs[a]), now)}
                 for a, b in combinations(runs, 2)]
        return dict(running=True, reference=ref, cameras=rows, pairs=pairs, pattern_ms=PATTERN_MS)
