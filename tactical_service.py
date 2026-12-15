"""Operator-controlled tactical analysis. Runs independently of requests and the encoder."""
import json
import logging
import re
import threading
import time
from uuid import uuid4

import ai_director as ai
import camera_control
import media_engine as media
import pitch_map
import tactical_history as history
from tactics import estimate, Fusion, Totals

log = logging.getLogger(__name__)


def max_age():
    """How old a sample may get. At a low analysis rate the next one takes longer to arrive:
    room for the wait between two pictures plus one slow detection."""
    return max(.9, 3 / ai._settings['fps'])


class Service:
    def __init__(self):
        self.lock = threading.RLock()
        self.config = dict(enabled=False, graphic=False, source='cam1', home='#e53935', away='#2563eb')
        self.reset()

    def reset(self):
        self.run = uuid4().hex
        self.latest = self.preview = None
        self.note = ''
        self.warning = ''
        self.showing = False
        self.renew = self.last_log = 0
        self.last_frame = None
        self.sid = self.key = None
        self.bindings = {}
        self.totals = Totals()
        self.fusion = Fusion()

    def configure(self, changes):
        with self.lock:
            if changes.keys() - self.config.keys():
                raise ValueError('Unknown analysis setting')
            cfg = {**self.config, **changes}
            if any(type(cfg[k]) is not bool for k in ('enabled', 'graphic')):
                raise ValueError('Switches require true or false')
            if cfg['source'] not in [*ai.match_cameras(), 'aligned']:
                raise ValueError('Choose a match camera or aligned production')
            if any(not isinstance(cfg[k], str) or not re.fullmatch('#[0-9a-fA-F]{6}', cfg[k]) for k in ('home', 'away')):
                raise ValueError('Choose two shirt colours')
            if cfg['home'].lower() == cfg['away'].lower():
                raise ValueError('Choose different shirt colours')
            if not cfg['enabled']:
                cfg['graphic'] = False
            if cfg['enabled'] and not ai._settings['enabled']:
                raise ValueError('Enable AI Director first')
            if any(self.config[k] != cfg[k] for k in cfg if k != 'graphic'):
                self.reset()
                cfg['graphic'] = False  # always arm separately
            if cfg['graphic'] and not self.config['graphic']:
                if not self.latest or self.latest['mode'] != 'pitch' or not 0 <= time.time()-self.latest['stamp'] < max_age():
                    raise ValueError('Wait for a live calibrated pitch')
            self.config = cfg
            if not cfg['graphic']:
                media.tactical_graphic()
                self.showing = False
            if not cfg['enabled']:
                (ai.OUT / 'tactics.json').unlink(missing_ok=True)
            return self.status()

    def status(self):
        with self.lock:
            fresh = self.latest and 0 <= time.time()-self.latest['stamp'] < max_age()
            return dict(config=self.config, cameras=ai.match_cameras(), sample=self.latest if fresh else None,
                        preview=self.preview if fresh else None, totals=self.totals.report(), showing=bool(fresh and self.showing),
                        note=self.note or ('Waiting for fresh detections' if self.config['enabled'] and not fresh else ''),
                        warning=self.warning)

    def hide(self, message):
        # Split the saved interval on loss of camera/clock/calibration health,
        # even if it recovers within the one-second integration timeout.
        self.key = None
        self.latest = self.preview = None
        self.note = message
        self.showing = False
        media.tactical_graphic()

    def select(self, data, now):
        source = self.config['source']
        available = {c: v for c, v in data['views'].items() if 0 <= now-v['stamp'] < max_age()}
        if source != 'aligned':
            if source not in available:
                raise ValueError('Waiting for '+source)
            available = {source: available[source]}
            if not available[source]['mapped']:
                return available
        else:
            available = {c: v for c, v in available.items() if v['mapped']}
            if len(available) < 2 or not media.tactical_group_valid(
                    data['group'], available, max(.75, 3 / ai._settings['fps'])):
                raise ValueError('Fusion needs two checked maps and a measured aligned program')
        current = ai.effective_pitch()
        if data['geometry'] != pitch_map.revision(current):
            raise ValueError('Waiting for current calibration')
        reports, _ = camera_control.recovery_inputs()
        ready = media.camera_readiness()
        mounts = ai._mounts()
        for c in available:
            report = reports.get(c, {})
            if (mounts.get(c) != 'fixed' or c not in current['cams']
                    or (report.get('control') or {}).get('tracking') or ready.get(c, {}).get('state') != 'ready'):
                raise ValueError(f'Check framing and camera readiness for {c}')
            # Only this camera's own marks count, not an edit to another camera's map.
            binding = ready[c]['generation'], current['cams'][c], current['pitch']
            known, zoom = self.bindings.setdefault(c, (binding, report.get('zoom')))
            # No zoom known (no report yet, or the phone is quiet for a while) is not a change.
            if zoom is None:
                zoom = report.get('zoom')
                self.bindings[c] = known, zoom
            if known != binding or report.get('zoom') not in (None, zoom):
                raise ValueError(f'{c} changed. Check calibration and restart analysis')
        return available

    def step(self):
        if not self.config['enabled']:
            return
        if not ai._settings['enabled']:
            self.configure({'enabled': False})
            return
        now = time.time()
        if now >= self.renew:
            ai._write_if_changed(ai.OUT / 'tactics.json', json.dumps(dict(self.config, run=self.run, until=now+12)))
            self.renew = now+4
        sid, writing = media.tactical_recording()
        if not sid:
            self.sid = None  # recording stopped: the totals stay and go on counting
        elif sid != self.sid:
            # Continue from this recording's log after Stop/Start or a server restart. While
            # the recorder restarts, sid stays and so do the totals.
            self.sid, self.last_log, self.warning = sid, 0, ''
            try:
                self.totals = history.totals(sid)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.totals = Totals()
                self.warning = f'Earlier analysis of this recording is unreadable: {exc}'
            self.hide('')
        state = ai._read_state()
        try:
            data = json.loads((ai.OUT / 'tracks.json').read_text())
        except (OSError, ValueError):
            data = {}
        if data.get('run') != self.run or data.get('pid') != state.get('pid') or state.get('phase') != 'running':
            return self.hide('Waiting for AI Director')
        if data.get('error'):
            return self.hide(data['error'])
        try:
            views = self.select(data, now)
        except ValueError as exc:
            return self.hide(str(exc))
        stamp = max(v['stamp'] for v in views.values())
        frame = data['epoch'], stamp
        if self.last_frame and self.last_frame[0] == frame[0] and stamp <= self.last_frame[1]:
            if stamp < self.last_frame[1]:
                return self.hide('Waiting for advancing frame timestamps')
            if not self.latest:
                return  # Do not reprocess a pre-outage or pre-recording frame.
            if self.config['graphic'] and self.latest['mode'] == 'pitch' and self.latest['players'] and media.tactical_program():
                self.showing = media.tactical_graphic(self.latest, max_age())
                return
            if not media.tactical_program():
                media.tactical_graphic()
                self.showing = False
            return
        self.last_frame = frame
        key = data['epoch'], data['geometry'], tuple(sorted(views))
        if self.key != key:
            self.epoch, self.key, self.fusion = uuid4().hex, key, Fusion()
        sample = estimate(views, self.fusion, data['pitch'])
        group = data.get('group') or {}
        sample.update(geometry=data['geometry'], group=group.get('session'), tick=group.get('tick'),
                      epoch=self.epoch, kits={k: self.config[k] for k in ('home', 'away')})
        self.latest, self.note = sample, ''
        self.preview = data.get('preview') if sample['mode'] == 'image' else None
        if stamp - self.last_log >= .4:
            self.last_log = stamp
            # During a recording the live totals count what the log holds, so both agree.
            count = not sid
            if writing:
                try:
                    count = history.append(sid, sample)
                    if count:
                        self.warning = ''
                except (OSError, ValueError) as exc:
                    self.warning = str(exc)
            if count:
                self.totals.add(sample)
        draw = self.config['graphic'] and sample['mode'] == 'pitch' and sample['players']
        self.showing = media.tactical_graphic(sample if draw else None, max_age())

    def worker(self, stop):
        while not stop.wait(.1):
            with self.lock:
                try:
                    self.step()
                except Exception:
                    self.hide('Analysis unavailable. Check server logs')
                    log.exception('Tactical analysis failed')
