import unittest
from unittest.mock import patch, Mock

from camera_recovery import Recovery
import media_engine as m
import camera_control as cc


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.r = Recovery(['cam1', 'cam2'])
        self.now = 100
        self.reports = {}
        self.bound = {}
        self.falcons = {}

    def tick(self, size, source='a', video=True):
        changes = self.r.update({'cam1': (source, size, video)}, self.now)
        self.now += 2
        return changes

    def status(self):
        return self.r.snapshot(self.now, self.reports, self.bound, self.falcons, {'cam1'}, {'cam1'})['cam1']

    def ready(self):
        self.assertEqual(self.tick(100), ['cam1'])
        self.assertEqual(self.status()['state'], 'stabilizing')
        self.assertEqual(self.tick(200), [])
        self.assertFalse(self.status()['eligible'])
        self.tick(300)
        self.assertTrue(self.status()['eligible'])

    def test_disconnect_counter_reset_and_replacement(self):
        self.ready()
        self.assertEqual(self.tick(400, 'b'), ['cam1'])
        self.assertFalse(self.status()['eligible'])
        self.assertEqual(self.tick(10, 'b'), ['cam1'])
        self.assertEqual(self.status()['generation'], 3)
        self.assertEqual(self.r.update({}, self.now), ['cam1'])
        self.assertEqual(self.status()['state'], 'offline')
        self.assertEqual(self.r.update({}, self.now), [])
        self.tick(500, 'b')
        self.assertEqual(self.status()['generation'], 4)

    def test_stalled_path_and_audio_only(self):
        self.ready()
        self.tick(300)
        self.assertEqual(self.status()['state'], 'stalled')
        for size in (400, 500, 600):
            self.tick(size)
        self.assertTrue(self.status()['eligible'])
        self.now += 8
        self.assertEqual(self.status()['state'], 'stalled')
        self.tick(700, video=False)
        self.assertEqual(self.status()['state'], 'connected')
        self.assertFalse(self.status()['eligible'])

    def test_chameleon_needs_post_connect_report_and_tracking(self):
        self.ready()
        self.bound['cam1'] = {'mount_id': 'mount'}
        self.reports['cam1'] = {'seen': 99, 'control': {'stream': 'live', 'tracking': True, 'gimbal': 'ready'}}
        self.assertFalse(self.status()['eligible'])
        self.reports['cam1']['seen'] = 105
        self.assertTrue(self.status()['eligible'])
        self.reports['cam1']['control']['gimbal'] = 'disconnected'
        self.assertFalse(self.status()['eligible'])
        self.reports['cam1']['control']['gimbal'] = 'ready'
        self.reports['cam1']['control']['tracking'] = False
        self.assertFalse(self.status()['eligible'])
        self.bound['cam1']['conflict'] = True
        self.assertEqual(self.status()['state'], 'conflict')
        self.assertEqual(self.status()['generation'], 1)

    def test_falcon_requires_live_bridge(self):
        self.ready()
        self.falcons['cam1'] = {'state': 'searching'}
        self.assertFalse(self.status()['eligible'])
        self.falcons['cam1']['state'] = 'live'
        self.assertTrue(self.status()['eligible'])

    def test_gap_in_polling_is_not_a_new_publisher(self):
        from camera_recovery import Feed
        feed = Feed()
        self.assertTrue(feed.observe(('conn-1', 100, True), 0))
        generation = feed.generation
        # Ten seconds without a status answer, same connection, counter went on.
        self.assertFalse(feed.observe(('conn-1', 900, True), 10))
        self.assertEqual(feed.generation, generation)
        # Without a connection name the gap still counts, and so does a counter that fell back.
        self.assertTrue(feed.observe(('conn-1', 50, True), 12))
        other = Feed()
        other.observe(('unknown', 100, True), 0)
        self.assertTrue(other.observe(('unknown', 900, True), 10))

    def test_media_reconnect_clears_only_affected_commands(self):
        with patch.object(cc, '_reports', {}), patch.object(cc, '_zoom_requests', {}), patch.object(cc, '_commands', {}):
            for cam in ('cam1', 'cam2'):
                cc.record_report(cam, dict(mode='gimbal', control_session='s', stream='live',
                                           gimbal='ready', tracking=False, remote_zoom=True, zoom=1))
                cc.request_action(cam, 'start_tracking')
                cc.request_zoom(cam, zoom=2)
            cc.media_changed(['cam1'])
            self.assertEqual(set(cc._zoom_requests), {'cam2'})
            self.assertEqual(set(cc._commands), {'cam2'})
            self.assertNotIn('seen', cc.get_reports()['cam1'])
