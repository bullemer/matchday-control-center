"""Clock estimates from shared visual events. All local timing uses monotonic seconds."""
from collections import deque
from dataclasses import dataclass
from itertools import combinations
from math import ceil
from statistics import median

# A slow, asymmetric pattern makes one lost edge or a regular blinking light fail closed.
PATTERN_MS = (1000, 1600, 1100, 2100, 1400, 1800, 1200)
FRAME_MS = 1000 / 30
MAX_AGE = 900
MIN_DRIFT_SPAN = 60


@dataclass(frozen=True)
class Event:
    pts: float
    received: float


class Board:
    """Recognize alternating light/dark transitions in the central area of the picture."""
    def __init__(self):
        self.edges = deque(maxlen=8)
        self.previous = None
        self.last = -float("inf")

    def push(self, event, brightness):
        before, self.previous = self.previous, brightness
        if before is None or abs(brightness - before) < 35 or event.pts - self.last < .35:
            return
        self.last = event.pts
        self.edges.append((event, brightness > before))
        if len(self.edges) != 8:
            return
        if any(up != (i % 2 == 0) for i, (_, up) in enumerate(self.edges)):
            return
        events = [edge for edge, _ in self.edges]
        for a, b, delay in zip(events, events[1:], PATTERN_MS):
            if abs((b.pts - a.pts) * 1000 - delay) > 160:
                return
        self.edges.clear()
        return events


def p95(values):
    return sorted(values)[ceil(len(values) * .95) - 1]


def fit(batches, now):
    """Pairs are (local, reference) events. Hold back the fourth and eighth in each run."""
    training, validation, lag = [], [], []
    for batch in batches:
        if len(batch) != 8:
            raise ValueError("A calibration requires all eight transitions")
        difference = median(ref.pts - local.pts for local, ref in batch)
        if training and abs(difference - median(d for _, d in training[-6:])) > .20:
            # A large timing step is a new clock, never a drift measurement.
            training.clear()
            validation.clear()
            lag.clear()
        for i, (local, ref) in enumerate(batch):
            target = validation if i in (3, 7) else training
            target.append((local.pts, ref.pts - local.pts))
            lag.append((local.received - ref.received) * 1000)
    if not training:
        return {"state": "learning", "events": 0}
    slopes = [(dy - dx) / (y - x) for (x, dx), (y, dy) in combinations(training, 2)
              if y - x >= MIN_DRIFT_SPAN]
    rate = median(slopes) if slopes else 0
    anchor = training[-1][0]
    offset = median(d - rate * (t - anchor) for t, d in training)
    errors = [abs(d - offset - rate * (t - anchor)) * 1000 for t, d in validation]
    age = max(0, now - batches[-1][-1][0].received)
    residual = p95(errors)
    state = "expired" if age >= MAX_AGE else "degraded" if residual >= FRAME_MS or abs(rate) > .001 else "measured"
    return dict(state=state, events=len(lag), checked=len(errors), age_s=int(age),
                correction_ms=round(offset * 1000, 2), anchor_s=round(anchor, 6),
                lag_ms=round(median(lag[-8:]), 2), p95_ms=round(residual, 2),
                worst_ms=round(max(errors), 2), drift_ppm=round(rate * 1e6, 2) if slopes else None)


def paired(local, reference):
    """Match only complete sequences observed together. Never align arbitrary stream starts."""
    return [list(zip(batch, ref)) for batch in local for ref in reference
            if abs(batch[-1].received - ref[-1].received) <= 4]
