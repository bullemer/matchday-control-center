"""Optional AI worker extension. No second decoder or model. Only fresh detections enter ByteTrack."""
import os
from types import SimpleNamespace
from uuid import uuid4

import cv2
import numpy as np

import director_scoring as ds

os.environ.setdefault("YOLO_AUTOINSTALL", "false")
import lap  # noqa: F401  Fail locally before Ultralytics attempts an automatic install.
from ultralytics.engine.results import Boxes
from ultralytics.trackers.byte_tracker import BYTETracker


class CameraTracker(BYTETracker):
    # Ultralytics normally resets the process-wide counter on construction. A second
    # camera (or a reconnect) must never recycle IDs still active on the first one.
    def reset_id(self):
        pass


def lab(rgb):
    return cv2.cvtColor(np.array([[rgb]], np.float32) / 255, cv2.COLOR_RGB2LAB)[0, 0]


def kit(frame, d, colours):
    """Median upper shirt, with a rejection region for other kits and ambiguous colours."""
    if d.h < 18 or d.w < 6:
        return 0
    x, y = d.x, d.y
    patch = frame[max(0, int(y-.30*d.h)):max(0, int(y-.05*d.h)),
                  max(0, int(x-.23*d.w)):max(0, int(x+.23*d.w))]
    if patch.size < 18:
        return 0
    sample = lab(np.median(patch.reshape(-1, 3), axis=0)[::-1])
    a, b = np.linalg.norm(colours - sample, axis=1)
    if min(a, b) > 48 or abs(a-b) < 14:
        return 0
    return 1 if a < b else -1


def point(mapping, x, y):
    if mapping and mapping.on_pitch(x, y, margin=0):
        return [round(float(v), 2) for v in mapping.to_pitch(x, y)]


def visible(mapping):
    length, width = mapping.pitch['length'], mapping.pitch['width']
    for i in range(16*10):
        p = mapping.to_image(((i % 16 + .5)/16-.5)*length, ((i//16+.5)/10-.5)*width)
        if p and 0 <= p[0] < 1280 and 0 <= p[1] < 720:
            yield i


class View:
    def __init__(self, fps, mapping):
        self.tracker = CameraTracker(SimpleNamespace(track_high_thresh=.5, track_low_thresh=.25,
                                     new_track_thresh=.5, track_buffer=max(2, round(min(fps, 10))),
                                     match_thresh=.82, fuse_score=False))
        self.votes = {}
        self.last = 0
        self.mapping = mapping
        self.cells = list(visible(mapping)) if mapping else []

    def update(self, frame, people, balls, colours, stamp):
        self.last = stamp
        h, w = frame.shape[:2]
        dets = ds.players(people, h)
        raw = [[d.x-d.w/2, d.y-d.h/2, d.x+d.w/2, d.y+d.h/2, d.conf, 0] for d in dets]
        rows = self.tracker.update(Boxes(np.array(raw, np.float32).reshape(-1, 6), (h, w)))
        tracks = []
        self.votes = {k: v for k, v in self.votes.items() if stamp-v[1] < 1.5}
        for row in rows:
            ident, d = int(row[4]), dets[int(row[-1])]
            vote = self.votes.get(ident, (0,))[0]*.78 + kit(frame, d, colours)
            self.votes[ident] = vote, stamp
            team = 'home' if vote > 1.4 else 'away' if vote < -1.4 else None
            foot = d.y + d.h/2
            tracks.append(dict(id=ident, team=team, confidence=round(float(d.conf), 3),
                               uv=[round(float(d.x/w), 4), round(float(foot/h), 4)],
                               xy=point(self.mapping, d.x, foot)))
        ball = None
        for b in sorted(balls, key=lambda x: -x.conf):
            if b.conf < ds.BALL_CONF:
                break
            xy = point(self.mapping, b.x, b.y+b.h/2)
            if not self.mapping or xy:
                ball = dict(uv=[round(float(b.x/w), 4), round(float(b.y/h), 4)], xy=xy,
                            confidence=round(float(b.conf), 3))
                break
        return dict(stamp=stamp, tracks=tracks, ball=ball, mapped=bool(self.mapping), cells=self.cells)


class Analysis:
    def __init__(self, config, fps):
        self.colours = np.array([lab(list(bytes.fromhex(config[k][1:]))) for k in ('home', 'away')])
        self.epoch = uuid4().hex
        self.fps = fps
        self.views = {}

    def measure(self, items, stamps, errors):
        output = {}
        for cam, frame, people, balls, mapping in items:
            stamp = stamps[cam]
            if errors.get(cam) is None or not 0 <= errors[cam] <= 3:
                mapping = None
            view = self.views.get(cam)
            if not view or view.mapping is not mapping or not 0 < stamp-view.last < 1.5:
                view = self.views[cam] = View(self.fps, mapping)
            output[cam] = view.update(frame, people, balls, self.colours, stamp)
        return output
