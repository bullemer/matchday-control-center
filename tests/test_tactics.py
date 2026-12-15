import csv
import io
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

import ai_director as ai
import app
import browser_overlay as overlay
import camera_control
import media_engine as media
import pitch_map
import recordings
import tactical_history as history
from tactical_service import Service
from tactics import Fusion, Totals, estimate


PITCH = pitch_map.DEFAULT_PITCH
KITS = {'home': '#ff0000', 'away': '#0000ff'}


def view(stamp=10, dx=0, opponent=8, ball=0):
    players = [dict(id=i+1, team='home' if i < 3 else 'away', xy=[x+dx, 0], uv=[.5, .5])
               for i, x in enumerate([0, -10, -20, opponent, 18, 30])]
    return dict(stamp=stamp, mapped=True, tracks=players, cells=list(range(80)),
                ball=dict(xy=[ball, 0], uv=[.5, .5]) if ball is not None else None)


def sample(stamp=10):
    return dict(estimate({'cam1': view(stamp)}, Fusion(), PITCH), epoch='a', kits=KITS)


class Estimates(unittest.TestCase):
    def test_overlap_same_team_deduplicates_and_opposition_does_not(self):
        f = Fusion()
        a, b = view(), view(dx=.25)
        row = estimate({'cam1': a, 'cam2': b}, f, PITCH)
        self.assertEqual(len(row['players']), 6)
        self.assertEqual(row['players'][0]['xy'], [.12, 0])
        self.assertEqual(row['owner'], 'home')
        self.assertEqual(row['shape']['away']['lines'], [1, 1, 1])
        self.assertTrue(all(v is None for v in row['control'][80:]))
        self.assertIn('home', row['control'][:80])
        self.assertIn('away', row['control'][:80])
        b['tracks'][0]['team'] = 'away'
        self.assertEqual(len(f.players({'cam1': a, 'cam2': b}, 10.2)), 7)

    def test_handoff_and_reacquisition_timeout(self):
        f = Fusion()
        first = f.players({'cam1': view()}, 10)
        second = f.players({'cam2': view(dx=.3)}, 10.2)
        third = f.players({'cam2': view()}, 12)
        self.assertEqual(first[0]['id'], second[0]['id'])
        self.assertNotEqual(second[0]['id'], third[0]['id'])

    def test_ambiguous_distances_and_same_camera(self):
        a, b = view(), view()
        a['tracks'][1]['xy'] = [.4, 0]
        self.assertEqual(len(Fusion().players({'cam1': a}, 1)), 6)
        self.assertEqual(len(Fusion().players({'cam1': a, 'cam2': b}, 1)), 8)

    def test_possession_abstains(self):
        for v in [view(ball=None), view(opponent=.4), view(ball=45)]:
            self.assertIsNone(estimate({'cam1': v}, Fusion(), PITCH)['owner'])
        row = estimate({'cam1': view(), 'cam2': view(ball=10)}, Fusion(), PITCH)
        self.assertTrue(row['conflict'])
        self.assertIsNone(row['ball'])
        self.assertIsNone(row['owner'])

    def test_timing_heat_and_unknown(self):
        total = Totals()
        for row in [sample(), dict(sample(10.5), owner=None), sample(11), sample(22),
                    dict(sample(22.5), epoch='b'), dict(sample(23), mode='image')]:
            total.add(row)
        self.assertEqual(total.report()['seconds'], dict(home=.5, unknown=.5, away=0))
        self.assertEqual(sum(total.heat['home']), 3)

    def test_group_rejects_fast_and_changed_clock(self):
        engine = SimpleNamespace(session='a', done=SimpleNamespace(is_set=lambda: False),
                                 ready={'cam1': True, 'cam2': True}, tokens={'cam1': 'x', 'cam2': 'y'})
        clocks = {c: dict(state='measured', clock_id=t) for c, t in engine.tokens.items()}
        group = dict(session='a', mono=time.monotonic(), tokens=engine.tokens.copy())
        with patch.object(media, '_aligned', engine), patch.object(media.sync_monitor, 'status', return_value={'cameras': clocks}):
            self.assertTrue(media.tactical_group_valid(group, clocks))
            engine.arrival = True
            self.assertFalse(media.tactical_group_valid(group, clocks))
            engine.arrival = False
            group['tokens']['cam1'] = 'z'
            self.assertFalse(media.tactical_group_valid(group, clocks))
            group.update(tokens=engine.tokens, mono=time.monotonic()-1)
            self.assertFalse(media.tactical_group_valid(group, clocks))


class Integration(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.service = Service()
        for context in (patch.object(ai, 'OUT', self.root), patch.dict(ai._settings, enabled=True),
                        patch.object(app, 'analytics', self.service),
                        patch.dict(app.app.config, OPERATOR_PASSWORD='test', OPERATOR_USER='ops'),
                        patch.object(recordings, 'RECORDINGS_DIR', self.root),
                        patch.object(recordings, 'free_bytes', return_value=10*recordings.GB),
                        patch.object(media, '_overlay_feeder', None)):
            self.enterContext(context)
        self.client = app.app.test_client()
        self.auth = ('ops', 'test')

    def test_api_opt_in_and_auth(self):
        self.assertEqual(self.client.get('/api/tactics').status_code, 401)
        for obj in [dict(home='#fff'), dict(source='cam6'), dict(enabled=1), dict(extra=0),
                    dict(home='#abcdef', away='#ABCDEF')]:
            self.assertEqual(self.client.post('/api/tactics', json=obj, auth=self.auth).status_code, 400)
        self.service.step()
        self.assertFalse((self.root / 'tactics.json').exists())
        data = self.client.post('/api/tactics', json=dict(enabled=True, graphic=True), auth=self.auth).get_json()
        self.assertTrue(data['config']['enabled'])
        self.assertFalse(data['config']['graphic'])
        self.service.step()
        self.assertTrue((self.root / 'tactics.json').exists())
        ai._settings['enabled'] = False
        self.service.step()
        self.assertFalse(self.service.config['enabled'])
        self.assertFalse((self.root / 'tactics.json').exists())

    def test_recording_and_exports(self):
        sid = recordings.create_session('720p', 'Test')
        recordings.new_part(sid)
        recordings.part_started(sid, 10)
        for i in range(10):
            self.assertTrue(history.append(sid, sample(10+i*.5)))
        file = history.path(sid)
        with file.open('a') as f:
            f.write('{')
        review = history.review(file, limit=3)
        self.assertEqual(review['totals']['seconds']['home'], 4.5)
        self.assertEqual(review['samples'][-1]['offset'], 4.5)
        self.assertLessEqual(len(review['samples']), 6)
        route = f'/api/recordings/{sid}/tactics'
        self.assertEqual(self.client.get(route).status_code, 401)
        self.assertEqual(self.client.get(route, auth=self.auth).get_json()['totals']['frames'], 10)
        rows = self.client.get(route+'?format=csv', auth=self.auth).get_data(as_text=True)
        self.assertEqual(len(list(csv.DictReader(io.StringIO(rows)))), 60)
        with self.client.get(route+'?format=jsonl', auth=self.auth) as download:
            self.assertEqual(download.data, file.read_bytes())
        self.assertEqual(self.client.get('/api/recordings/bad/tactics', auth=self.auth).status_code, 400)
        with patch.object(recordings, 'free_bytes', return_value=0), self.assertRaises(ValueError):
            history.append(sid, sample(16))

    def test_partial_tail_recovery_and_review_gaps(self):
        sid = recordings.create_session('720p', 'Test')
        recordings.new_part(sid)
        recordings.part_started(sid, 10)
        file = history.path(sid)
        history.append(sid, sample(10))
        with file.open('a') as f:
            f.write('{"stamp":')
        for i in range(10):
            history.append(sid, sample(20+i*.5))
        review = history.review(file, limit=3)
        self.assertEqual(review['totals']['frames'], 11)
        self.assertEqual(review['samples'][0]['coverage']['until'], 1)
        self.assertEqual(review['samples'][-1]['coverage']['until'], 15.5)
        self.assertEqual(review['totals']['seconds']['home'], 4.5)

    def test_graphic_preserves_pixels_outside_field_and_resets_on_base_change(self):
        from tactical_graphic import compose
        base = Image.open(io.BytesIO(overlay.BLANK)).convert('RGBA')
        for colour in ((122, 34, 48, 77), (243, 128, 22, 234)):
            base.paste(colour, (0, 0, 1920, 1080))
            buf = io.BytesIO()
            base.save(buf, format='PNG')
            for x in (-40, 35):
                row = sample()
                row['ball']['xy'][0] = x
                rendered = Image.open(io.BytesIO(compose(buf.getvalue(), row)))
                ref = Image.open(io.BytesIO(compose(overlay.BLANK, row)))
                self.assertEqual(rendered.tobytes(), Image.alpha_composite(ref, base).tobytes())

    def test_source_geometry_and_freshness(self):
        s = self.service
        s.configure({'enabled': True})
        now = time.time()
        current = dict(cams={'cam1': []}, pitch=PITCH)
        data = dict(epoch='x', run=s.run, views={'cam1': view(now)}, group=None,
                    geometry=pitch_map.revision(current), pitch=PITCH)
        data['pid'] = 123
        state = dict(phase='running', pid=123)

        def step():
            (self.root / 'tracks.json').write_text(json.dumps(data))
            s.step()

        ready = {'cam1': dict(generation=1, state='ready')}
        reports = {'cam1': dict(zoom=1)}
        with patch.object(ai, '_read_state', return_value=state), patch.object(ai, '_mounts', return_value={'cam1':'fixed'}), \
                patch.object(ai, 'effective_pitch', return_value=current), patch.object(media, 'camera_readiness', return_value=ready), \
                patch.object(camera_control, 'recovery_inputs', return_value=(reports, {})):
            step()
            step()
            self.assertEqual(s.status()['totals']['frames'], 1)
            self.assertEqual(s.status()['sample']['owner'], 'home')
            data['views']['cam1']['stamp'] = now - .1
            step()
            self.assertIsNone(s.latest)
            data['views']['cam1']['stamp'] = time.time()
            step()
            epoch = s.latest['epoch']
            ready['cam1']['state'] = 'stalled'
            step()
            ready['cam1']['state'] = 'ready'
            step()
            self.assertIsNone(s.latest)
            data['views']['cam1']['stamp'] = time.time()
            step()
            self.assertNotEqual(epoch, s.latest['epoch'])
            reports['cam1']['zoom'] = 2
            step()
            self.assertIsNone(s.status()['sample'])
            data['geometry'] = 'wrong'
            step()
            self.assertIn('calibration', s.note)
            data['views']['cam1']['mapped'] = False
            data['views']['cam1']['stamp'] = time.time()
            step()
            self.assertEqual(s.status()['sample']['mode'], 'image')
            data['views']['cam1']['stamp'] -= 2
            step()
            self.assertIsNone(s.status()['sample'])

    def test_fusion_requires_alignment_and_disarms_on_stop(self):
        s = self.service
        s.configure(dict(enabled=True, source='aligned'))
        now = time.time()
        cameras = ['cam1', 'cam2']
        current = dict(cams=dict.fromkeys(cameras, []), pitch=PITCH)
        state = dict(phase='running', pid=10)
        data = dict(epoch='x', run=s.run, views={c: view(now) for c in cameras}, pid=10,
                    group=dict(session='aligned', tick=40), geometry=pitch_map.revision(current), pitch=PITCH)
        (self.root / 'tracks.json').write_text(json.dumps(data))
        ready = {c: dict(generation=1, state='ready') for c in cameras}
        with patch.object(ai, '_read_state', return_value=state), \
                patch.object(ai, '_mounts', return_value=dict.fromkeys(cameras, 'fixed')), \
                patch.object(ai, 'effective_pitch', return_value=current), \
                patch.object(media, 'camera_readiness', return_value=ready), \
                patch.object(camera_control, 'recovery_inputs', return_value=({}, {})), \
                patch.object(media, 'tactical_group_valid', return_value=False) as valid:
            s.step()
            self.assertIsNone(s.latest)
            with self.assertRaises(ValueError):
                s.configure({'graphic': True})
            valid.return_value = True
            s.step()
            self.assertEqual(len(s.latest['players']), 6)
            self.assertEqual(s.latest['tick'], 40)
            self.assertTrue(s.configure({'graphic': True})['config']['graphic'])
            ready['cam1']['generation'] += 1
            s.step()
            self.assertIsNone(s.latest)
            self.assertFalse(s.configure({'enabled': False})['config']['graphic'])

    def test_average_tracks_and_ball_coverage_for_moving_source(self):
        total = Totals()
        for stamp, ball in [(0, None), (.5, 0)]:
            v = view(stamp=stamp, ball=ball)
            v['mapped'] = False
            total.add(dict(estimate({'cam1':v}, Fusion(), None), epoch='a'))
        report = total.report()
        self.assertEqual(report['mean_visible'], dict(home=3, away=3, unknown=0))
        self.assertEqual(report['ball_frames'], 1)
        self.assertEqual(sum(report['seconds'].values()), 0)

    def test_graphic_priority_expiry_replay_and_scoreboard_change(self):
        file = self.root / 'overlay.png'
        base = Image.open(io.BytesIO(overlay.BLANK)).convert('RGBA')
        base.putpixel((1550, 850), (255, 0, 200, 255))
        base.save(file)
        feeder = overlay.OverlayFeeder(file)
        with patch.object(media, '_overlay_feeder', feeder), patch.object(media, '_active_camera', 'cam1'), \
                patch.object(media, '_layout', {'mode':'single'}), patch.object(media, '_replay', None), \
                patch.object(media, 'get_active_camera', return_value='cam1'):
            self.assertTrue(media.tactical_graphic(sample(time.time())))
            image = Image.open(io.BytesIO(feeder._current()))
            self.assertEqual(image.getpixel((1550, 850)), (255, 0, 200, 255))
            self.assertGreater(image.getpixel((1570, 850))[3], 0)
            with patch.object(media, '_replay', {'active':True}):
                self.assertEqual(feeder._current(), file.read_bytes())
            with patch.object(media, '_layout', {'mode':'pip'}):
                self.assertEqual(feeder._current(), file.read_bytes())
            with patch('browser_overlay.time.monotonic', return_value=feeder.graphic[1]+1):
                self.assertEqual(feeder._current(), file.read_bytes())
            overlay.write_frame(file, overlay.BLANK)
            self.assertEqual(feeder._current(), overlay.BLANK)


if __name__ == '__main__':
    unittest.main()
