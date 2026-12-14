import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import app
import camera_control as cc
import camera_identity as ids
import falcon_cameras as falcons
import media_engine as media


class CameraIdentityTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module, key, value in [(ids, '_path', None), (ids, '_bindings', {}), (ids, '_conflicts', {}),
                                   (falcons, '_assigned', {}), (falcons, 'SETTING', base / 'falcons.json'),
                                   (media, '_camera_info', {}), (media, 'CAMERA_SETTING', base / 'cams.json')]:
            self.enterContext(patch.object(module, key, value))
        self.enterContext(patch.object(app, 'camera_password', return_value=''))
        self.enterContext(patch.dict(app.app.config, OPERATOR_PASSWORD='pw', OPERATOR_USER='operator'))
        ids.load(base / 'bindings.json')
        cc.reset()
        self.addCleanup(cc.reset)
        self.client = app.app.test_client()
        self.phone = {'installation_id': str(uuid.uuid4())}
        self.rig = dict(self.phone, mount_id=str(uuid.uuid4()))
        self.other = {'installation_id': str(uuid.uuid4())}

    def report(self, device, cam='cam1', **fields):
        return self.client.post('/api/camera-report/' + cam, json=dict(device, **fields))

    def bind(self, device, **fields):
        return self.client.post('/api/cameras/cam1/binding', json=dict(device, **fields), auth=('operator', 'pw'))

    def test_persistent_rig_rejects_replacements_before_settings(self):
        self.assertEqual(self.report(self.rig, mode='gimbal').status_code, 200)
        self.assertEqual(self.bind(self.rig).status_code, 200)
        cc.reset()
        ids.load(ids._path)
        with patch.object(app, 'apply_phone_settings') as apply:
            for wrong in ({}, self.phone, self.other, dict(self.other, mount_id=self.rig['mount_id']),
                          dict(self.phone, mount_id=str(uuid.uuid4()))):
                self.assertEqual(self.report(wrong, settings={'mode': 'reporter'}).status_code, 409)
            apply.assert_not_called()
        self.assertTrue(cc.bindings()['cam1']['conflict'])
        self.assertEqual(self.report(self.rig, mode='gimbal').status_code, 200)
        self.assertEqual(self.report(self.phone, 'cam2').status_code, 409)
        self.assertEqual(self.report(dict(self.other, mount_id=self.rig['mount_id']), 'cam2').status_code, 409)
        self.assertEqual(self.report(self.other, 'cam2').status_code, 200)
        self.assertEqual(self.bind(self.other, release=True).status_code, 409)
        self.assertEqual(self.bind(self.rig, release=True).status_code, 200)
        self.assertNotIn('cam1', cc.get_reports())
        ids.load(ids._path)
        self.assertEqual(self.report(self.rig, 'cam2').status_code, 200)

    def test_operator_and_fresh_report_required(self):
        self.assertEqual(self.bind(self.phone).status_code, 409)
        self.assertEqual(self.report({'installation_id': 'not-an-id'}).status_code, 400)
        self.assertEqual(self.report(self.phone, mode='gimbal').status_code, 200)
        self.assertEqual(self.bind(self.phone).status_code, 409)
        self.assertEqual(self.report(self.phone, mode='fixed').status_code, 200)
        self.assertEqual(self.client.post('/api/cameras/cam1/binding', json=self.phone).status_code, 401)
        cc._reports['cam1']['at'] -= cc.REPORT_STALE + 1
        self.assertEqual(self.bind(self.phone).status_code, 409)

    def test_direct_falcon_is_exclusive_and_persistent(self):
        self.report(self.phone)
        self.bind(self.phone)
        def assign():
            return self.client.post('/api/cameras/cam1/falcon', json={'id': 'Xbt-F-ab1234'}, auth=('operator', 'pw'))
        self.assertEqual(assign().status_code, 409)
        self.bind(self.phone, release=True)
        self.report(self.other)
        self.assertEqual(assign().status_code, 200)
        self.assertNotIn('cam1', cc.get_reports())
        falcons._assigned = None
        self.assertEqual(self.report(self.phone).status_code, 409)
        self.assertEqual(falcons.assigned('cam1')['id'], 'Xbt-F-ab1234')
        info = media._camera_source_info('cam1')
        self.assertIn('falcon', info['device_aliases'])
        self.assertNotIn('ab1234', str(info))

    def test_upload_must_match_bound_iphone(self):
        self.report(self.phone, mode='gimbal', app='touchline 0.1')
        self.assertEqual(self.bind(self.phone).status_code, 200)
        for endpoint in ('still', 'recording'):
            path = '/api/camera-report/cam1/' + endpoint
            self.assertEqual(self.client.post(path).status_code, 409)
            self.assertEqual(self.client.post(path, headers={'X-Installation-ID': self.other['installation_id']}).status_code, 409)
        epoch = cc.check_upload('cam1', self.phone['installation_id'])
        self.assertEqual(self.bind(self.phone, release=True).status_code, 200)
        with self.assertRaises(ids.Conflict):
            cc.check_upload('cam1', self.phone['installation_id'], epoch=epoch, commit=self.fail)

    def test_swap_drops_zoom_and_tracking_even_with_reused_session(self):
        state = dict(mode='gimbal', control_session='session', gimbal='ready', tracking=False,
                     stream='live', remote_zoom=True, zoom=1)
        cc.record_report('cam1', dict(self.rig, **state))
        cc.request_action('cam1', 'start_tracking')
        cc.request_zoom('cam1', zoom=2)
        result = cc.record_report('cam1', dict(self.other, **state))
        self.assertNotIn('action', result)
        self.assertIsNone(result['zoom'])

    def test_release_wakes_old_poll_without_new_commands(self):
        self.report(self.phone)
        self.bind(self.phone)
        waiting = threading.Event()
        with patch.object(cc, '_safe_tally', side_effect=lambda _: waiting.set()):
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(cc.record_report, 'cam1', dict(self.phone, wait=True, zoom_seq=cc._SEQ_BASE), hold=3)
                self.assertTrue(waiting.wait(1))
                self.assertEqual(self.bind(self.phone, release=True).status_code, 200)
                with self.assertRaises(ids.Conflict):
                    future.result(1)
