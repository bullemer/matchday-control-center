"""Single pending batch. Slow analysis may skip frames but cannot queue up live video."""
import base64
import json
import os
import threading
import time


class Feed:
    def __init__(self, out, fps):
        self.path = out / 'tactics.json'
        self.output = out / 'tracks.json'
        self.fps = fps
        self.check_at = 0
        self.condition = threading.Condition()
        self.pending = self.config = self.thread = None
        self.failed = None
        self.result = None

    def offer(self, rounds, need, results, maps, group, revision):
        now = time.monotonic()
        if now >= self.check_at:
            self.check_at = now + .5
            try:
                self.config = json.loads(self.path.read_text())
                if not isinstance(self.config.get('run'), str) or time.time() > self.config['until']:
                    self.config = None
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                self.config = None
        if not self.config:
            self.result = None
            return
        if not need or self.failed == self.config['run']:
            return
        if not self.thread:
            self.thread = threading.Thread(target=self._run, daemon=True, name='tactical-tracking')
            self.thread.start()
        items = [rounds[i] for i in need if not results[rounds[i][0]]['quality']['frozen']]
        source = self.config.get('source', 'aligned')
        if source != 'aligned':
            items = [item for item in items if item[0] == source]
            if not items and results.get(source, {}).get('online') and not results[source]['quality']['frozen']:
                return  # another reader advanced. Preserve the selected camera's last valid sample.
        stamps = {c: results[c]['frame_t'] for c, *_ in items}
        with self.condition:
            self.pending = (self.config, items, stamps, dict(maps.errors), maps.pitch, maps.revision, group, revision)
            self.condition.notify()

    def _run(self):
        key = analysis = None
        while True:
            with self.condition:
                if not self.condition.wait_for(lambda: self.pending, timeout=3):
                    key = analysis = None
                    continue
                batch, self.pending = self.pending, None
            config, items, stamps, errors, pitch, geometry, group, revision = batch
            try:
                from tactical_tracking import Analysis
                if key != (config['run'], revision):
                    analysis = Analysis(config, self.fps)
                    key = config['run'], revision
                views = analysis.measure(items, stamps, errors)
                result = dict(run=config['run'], epoch=analysis.epoch, views=views, group=group,
                              geometry=geometry, pitch=pitch)
                if len(items) == 1 and not next(iter(views.values()))['mapped']:
                    # Same frame as the dots, exclusively for the operator's image-space view.
                    import cv2
                    thumb = cv2.resize(items[0][1], (640, 360), interpolation=cv2.INTER_AREA)
                    ok, jpg = cv2.imencode('.jpg', thumb, [cv2.IMWRITE_JPEG_QUALITY, 65])
                    if ok:
                        result['preview'] = base64.b64encode(jpg).decode('ascii')
            except Exception as exc:
                self.failed = config['run']
                result = dict(run=self.failed, error=f'{type(exc).__name__}: {exc}'[:180])
            finally:
                del items, batch
            # Publish immediately. Piggybacking on the next director status adds one full
            # inference period, enough to invalidate an otherwise fresh aligned group.
            try:
                tmp = self.output.with_suffix('.tmp')
                tmp.write_text(json.dumps(dict(result, pid=os.getpid()), allow_nan=False))
                tmp.replace(self.output)
                self.result = result
            except (OSError, ValueError, TypeError):
                self.result = None
