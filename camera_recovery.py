"""Per-slot media continuity, independent of the lifetime of a phone control session."""
from dataclasses import dataclass
import threading

# The media supervisor normally polls every two seconds.
SETTLE_S = 3.0
STALE_S = 7.0


@dataclass
class Feed:
    generation: int = 0
    source: str | None = None
    sampled: float = 0
    received: int = 0
    since: float = 0
    advances: int = 0
    video: bool = False
    stalled: bool = False

    def observe(self, sample, now):
        """Return True on a publisher boundary, including counter resets on the same path."""
        if sample is None:
            changed = self.source is not None
            self.source = None
            return changed
        source, received, video = sample
        # MediaMTX names every connection. With the same name and a counter that only grew,
        # a gap in our own polling is not a new publisher (and must not cost the calibration).
        gap = now - self.sampled > STALE_S and source == "unknown"
        changed = (self.source != source or received < self.received or gap or self.video != video)
        if changed:
            self.generation += 1
            self.since, self.advances, self.stalled = now, 0, False
        elif received > self.received:
            if self.stalled:
                self.since = now
            self.advances += 1
            self.stalled = False
        else:
            self.advances, self.stalled = 0, True
        self.source, self.sampled, self.received, self.video = source, now, received, video
        return changed

    def describe(self, now, report, binding, falcon, tracking):
        if self.source is None:
            if falcon:
                return "connecting", "Waiting for Falcon video"
            if report:
                return ("identified" if binding else "discovered"), "Waiting for video"
            return "offline", "Waiting for camera"
        if now - self.sampled > STALE_S:
            return "stalled", "Media status is stale"
        if not self.video:
            return "connected", "Waiting for a video track"
        if self.stalled:
            return "stalled", "No incoming data"
        if falcon and falcon.get("state") != "live":
            return "connecting", "Waiting for the Falcon bridge"
        if binding:
            if binding.get("conflict"):
                return "conflict", "Check the phone and slot"
            if not report or report["seen"] < self.since:
                return "checking", "Waiting for a fresh phone report"
            control = report.get("control")
            if control and control["stream"] != "live":
                return "checking", "Phone has not confirmed streaming"
            if tracking and "mount_id" in binding:
                if not control or control["gimbal"] != "ready":
                    return "checking", "Check Chameleon connection"
                if not control["tracking"]:
                    return "checking", "Start tracking on the Chameleon"
        if self.advances < 2 or now - self.since < SETTLE_S:
            return "stabilizing", "Checking incoming video"
        return "ready", "Input stable"


class Recovery:
    def __init__(self, cameras):
        self.feeds = {cam: Feed() for cam in cameras}
        self.lock = threading.Lock()

    def update(self, samples, now):
        with self.lock:
            return [cam for cam, feed in self.feeds.items() if feed.observe(samples.get(cam), now)]

    def generations(self):
        with self.lock:
            return {cam: feed.generation for cam, feed in self.feeds.items() if feed.source is not None}

    def snapshot(self, now, reports, bindings, falcons, tracking, eligible):
        result = {}
        with self.lock:
            for cam, feed in self.feeds.items():
                state, reason = feed.describe(now, reports.get(cam), bindings.get(cam), falcons.get(cam),
                                              cam in tracking)
                result[cam] = dict(state=state, reason=reason, generation=feed.generation,
                                   eligible=state == "ready" and cam in eligible)
        return result
