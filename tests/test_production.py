import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, MagicMock

import ai_director as ai
import aligned_switcher as sw
import director_scoring as ds
import media_engine as m
import pitch_map
from play_state import Play, rank
import shot_policy as policy


class PlayTests(unittest.TestCase):
    def test_vote_once_and_reject_spare(self):
        tracker = Play()
        for i in range(10):
            x = -25-i
            play = tracker.update(i*.1, [('a', x, 0, .6), ('a', x+1, 0, .5),
                                         ('b', x, 0, .7), ('c', 34, 2, .99)]*2, [])
            self.assertEqual(play['contributors'], ['a','b'])
            self.assertAlmostEqual(play['xy'][0], x)
        self.assertAlmostEqual(play['forecast'][0], -39, places=1)
        self.assertEqual(tracker.update(1, [('c',34,2,1)], [])['kind'], 'prediction')
        self.assertEqual(tracker.update(1.5, [], [[-33,2]]*3)['kind'], 'players')
        self.assertEqual(tracker.update(3, [], [])['kind'], 'unknown')

    def test_disagreeing_projections_do_not_create_goal(self):
        play = Play().update(0, [('a',36,2,.8), ('b',-36,2,.9)], [])
        self.assertEqual(play['kind'], 'conflict')
        self.assertNotIn('xy', play)
        self.assertEqual(len(play['hypotheses']), 2)

    def test_require_visible_approach(self):
        settings = {'a': dict(shot_role='left_goal', shot_policy=policy.DEFAULT)}
        row = dict(ball=dict(seen=True), framed=True)
        for x, visible, ok in [(-32,True,True),(-20,True,False),(-33,False,False),(36,True,False)]:
            row['ball']['seen'] = visible
            play = Play().update(0, [('a',x,1,.6),('b',x,1,.7)], [])
            scores, _ = rank({'a':70}, dict(play=play,cams={'a':row}),settings,pitch_map.DEFAULT_PITCH)
            self.assertEqual('a' in scores, ok)

    def test_roles_do_not_change_scores_without_live_play(self):
        settings = {'wide': dict(shot_role='tactical', shot_policy=policy.DEFAULT),
                    'goal': dict(shot_role='left_goal', shot_policy=policy.DEFAULT),
                    'hand': dict(shot_role='main', shot_policy=dict(policy.DEFAULT, selection='manual'))}
        cams = {c: {} for c in settings}
        scores, reasons = rank({'wide': 50, 'goal': 60, 'hand': 90}, dict(play={}, cams=cams), settings,
                               pitch_map.DEFAULT_PITCH)
        self.assertEqual(scores, {'wide': 50, 'goal': 60})
        # With the synchronised program and an uncertain ball the wide view gets its bonus.
        scores, _ = rank({'wide': 50, 'goal': 60}, dict(play=dict(kind='unknown'), cams=cams), settings,
                         pitch_map.DEFAULT_PITCH)
        self.assertEqual(scores, {'wide': 65})

    def test_policies(self):
        for bad in [dict(max_zoom=float('nan')),dict(approach_m=True),dict(remote_motion=True),
                    dict(tracking='always'),dict(selection='auto')]:
            with self.assertRaises(ValueError):
                policy.policy(bad, 'unassigned')
        limited = policy.policy(dict(zoom='limited',max_zoom=2), 'main')
        self.assertTrue(policy.restriction(limited, {'zoom':3}))
        self.assertFalse(policy.restriction(limited, {'zoom':2}))
        self.assertEqual(m._clean_camera('cam5', {'shot_policy':{'selection':'auto'}})['shot_policy']['selection'], 'manual')

    def test_low_disk_drops_samples(self):
        with tempfile.TemporaryDirectory() as root, patch.object(m.recordings, 'RECORDINGS_DIR', Path(root)):
            sid = '20261214-000001'
            folder = Path(root) / sid
            folder.mkdir()
            (folder/'session.json').write_text('{}')
            with patch.object(m.recordings, 'free_bytes', return_value=0):
                self.assertFalse(m.recordings.director_event(sid, {'tick':3}))
            with patch.object(m.recordings, 'free_bytes', return_value=10*m.recordings.GB):
                self.assertTrue(m.recordings.director_event(sid, {'tick':4}))
            event = json.loads((folder/'director.jsonl').read_text())
            self.assertEqual((event['v'],event['tick']), (1,4))

    def test_drift_compensation_on_frame_boundaries(self):
        from scripts.benchmark_sync import synthetic
        for ppm in (-50,50):
            fit = synthetic(400,ppm)
            for i in range(1,101):
                local = i*6.
                shared = local*(1+ppm/1e6)+.4
                self.assertAlmostEqual(sw.local_time(shared,fit),local,places=5)

    def test_aligned_audio_preserves_mute_and_delays_commentary(self):
        with patch.object(m.sync_monitor,'switcher',MagicMock(delay=.8)), patch.multiple(
                m,_probe=lambda c:{"audio","video"},_mic_delay_ms=200,
                _usb_device_available=lambda d: d=="hw:1",_layout=dict(mode="single"),_scoreboard_filter=lambda *a:"null"):
            cmd,channels,*_ = m._relay_command("aligned",{"usb:hw:1":0})
            self.assertIn("adelay=delays=1000:all=1", " ".join(cmd))
            self.assertNotIn("aligned",channels)
            _,channels,*_ = m._relay_command("aligned",{"usb:missing":0})
            self.assertFalse(channels)

    def test_audio_splice_and_gap(self):
        data, n = sw.audio_slice([(4,b'a'*16),(9,b'b'*16)], 6)
        self.assertEqual(data[:28], b'a'*8 + bytes(4) + b'b'*16)
        self.assertEqual(n,6)
        self.assertEqual(len(data),6400)

    def test_reset_and_stall(self):
        engine = sw.Switcher(MagicMock(reference='a'),'unused',1280,720)
        pic = MagicMock(width=1280,height=720)
        rows = {'a':dict(clock_id=1,state='reference')}
        engine.ingest('a',1,20,pic)
        self.assertTrue(engine._select(rows,20))
        self.assertFalse(engine._select(rows,22))
        engine.ingest('a',2,0,pic)
        self.assertFalse(engine._select(rows,0))
        rows['a']['clock_id'] = 2
        self.assertTrue(engine._select(rows,0))


class DirectorTests(unittest.TestCase):
    def setUp(self):
        self.cams = ['cam1','cam2']
        self.engine = MagicMock(session='session', current='cam1', reference='cam1', cut_ms=[5])
        self.engine.done = threading.Event()
        self.engine.ready = dict.fromkeys(self.cams, True)
        self.engine.tokens = dict(cam1='a',cam2='b')
        self.engine.take.side_effect = lambda dest, guard: (guard(), 'test')
        self.clock = {c:dict(state='reference' if c=='cam1' else 'measured',clock_id=t)
                      for c,t in self.engine.tokens.items()}
        self.rows = {c:dict(generation=1, eligible=True) for c in self.cams}
        self.group = dict(session='session',tick=54,mono=time.monotonic(),tokens=dict(self.engine.tokens))
        info = {c:dict(m._default_camera(c),shot_role='tactical' if c=='cam1' else 'left_goal',
                       wide=c=='cam1',shot_policy=dict(policy.DEFAULT,selection='auto')) for c in self.cams}
        info.update({c:m._default_camera(c) for c in m.MATCH_CAMERAS if c not in info})
        self.enterContext(patch.multiple(m,_camera_info=info,_aligned=self.engine,_armed=None,
            _active_camera='cam1',_pending_camera=None,_replay=None,_generation=1,_manual_cut_at=-1e9,
            _layout=dict(mode='single'),_cut_seconds=0,_cut_source='manual',_save_program=MagicMock(),
            _log_cut=MagicMock(),get_mediamtx_running=lambda:True,camera_readiness=lambda:self.rows,
            get_active_camera=lambda:m._active_camera, get_stream_status=lambda:dict(active_camera=m._active_camera)))
        self.enterContext(patch.object(m.sync_monitor,'status',return_value=dict(cameras=self.clock)))
        self.enterContext(patch.object(m._recovery,'generations',return_value=dict.fromkeys(self.cams,1)))
        self.state = dict(aligned=self.group,updated=time.time(),cams={c:dict(online=True,frame_t=time.time(),
                          map_error=1,score=70 if c=='cam2' else 40,ball=dict(seen=True),mapped=True,framed=True) for c in self.cams},
                          play=Play().update(1,[(c,-36,1,.8) for c in self.cams],[]))
        self.enterContext(patch.multiple(ai,_settings=dict(enabled=True,suggest=True),_proc=MagicMock(),
            _suggestion=None,_suggester=ds.Suggester(),_on_air=dict(cam='cam1',since=0),
            _read_state=lambda:self.state,_log_finished=MagicMock()))
        ai._proc.poll.return_value = None
        self.enterContext(patch.object(ai, 'effective_pitch', return_value={}))
        self.state['geometry'] = pitch_map.revision({})
        ai.arm()

    def test_operator_cut_goes_through_when_the_angle_is_not_aligned(self):
        with patch.object(m, '_replace_relay', return_value=(True, 'regular')) as regular:
            # Aligned: frame-accurate cut inside the synchronised program.
            self.assertEqual(m.switch_camera('cam2'), (True, 'test'))
            regular.assert_not_called()
            # Momentarily not aligned: a regular cut instead of a refusal.
            self.engine.ready['cam1'] = False
            self.assertEqual(m.switch_camera('cam1'), (True, 'regular'))
            regular.assert_called_once()
            # The aligned cut itself failed (expired, another one pending): same.
            self.engine.ready['cam1'] = True
            self.engine.take.side_effect = lambda dest, guard: (False, 'Aligned cut expired or cancelled')
            self.assertEqual(m.switch_camera('cam1'), (True, 'regular'))
            self.assertEqual(regular.call_count, 2)

    def test_sustained_lead(self):
        for t in (10,11):
            self.assertIsNone(ai._update_suggestion(t,direct=True))
            self.engine.take.assert_not_called()
        item = ai._update_suggestion(12,direct=True)
        self.assertIn('confirmed',item['reason'])
        self.assertEqual(item['expires'],27)
        self.assertEqual(m._active_camera,'cam2')
        self.assertEqual(m._cut_source,'auto')

    def test_stale_worker(self):
        self.group['mono'] -= 2
        ai._update_suggestion(10,direct=True)
        self.assertIsNone(m._armed)

    def test_frozen_angle(self):
        self.state['cams']['cam2']['quality'] = dict(frozen=True)
        ai._update_suggestion(10,direct=True)
        self.assertIsNone(m._armed)

    def test_reconnect(self):
        self.rows['cam2']['generation'] += 1
        self.assertFalse(m.director_take('cam2',self.group)[0])
        self.assertIsNone(m._armed)

    def test_clock_change(self):
        self.clock['cam2']['clock_id']='replacement'
        self.assertFalse(m.director_take('cam2',self.group)[0])
        self.assertIsNone(m._armed)

    def test_pose_change(self):
        with patch.object(m.camera_control, 'recovery_inputs', return_value=({'cam2':{'zoom':1.5}},{})):
            self.assertFalse(m.director_take('cam2',self.group)[0])
        self.assertIsNone(m._armed)

    def test_update_invalidates_map(self):
        self.state['geometry'] = 'old'
        ai._update_suggestion(10,direct=True)
        self.assertIsNone(m._armed)
        with self.assertRaises(ValueError):
            ai.arm()

    def test_approval_is_rechecked_before_frame(self):
        def replace(cam, guard):
            self.engine.tokens['cam1'] = 'new'
            return guard(), 'reconnected'
        self.engine.take.side_effect = replace
        self.assertFalse(m.director_take('cam2',self.group)[0])
        self.assertEqual(m._active_camera, 'cam1')

    def test_no_unapproved_layout(self):
        m._layout = dict(mode='split')
        self.assertFalse(m.director_take('cam2',self.group)[0])
        self.assertIsNone(m._armed)

    def test_ignoring_a_proposal_disarms(self):
        ai._update_suggestion(10)
        ai._update_suggestion(13)
        self.assertTrue(ai.ignore_suggestion())
        self.assertIsNone(m._armed)

    def test_replay(self):
        m._replay = {'active':True}
        self.assertFalse(m.director_take('cam2',self.group)[0])
        self.assertIsNone(m._armed)

    def test_manual_priority(self):
        m._manual_cut_at = time.monotonic()
        self.assertFalse(m.director_take('cam2',self.group)[0])
        self.engine.take.assert_not_called()

    def test_disarm_on_tick(self):
        def take(cam,guard):
            m.disarm()
            return guard(), 'disarmed'
        self.engine.take.side_effect = take
        self.assertFalse(m.director_take('cam2',self.group)[0])
        self.assertEqual(m._active_camera,'cam1')
