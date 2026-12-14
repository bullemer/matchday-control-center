import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import camera_control as cc


REPORT = {'battery': 78, 'charging': False, 'temp_c': 36.5, 'thermal': 'none', 'zoom': 0.6,
          'zoom_min': 0.6, 'zoom_max': 10.0, 'remote_zoom': True, 'mode': 'fixed', 'app': 'chameleon-stream 0.7.0'}


class CameraControlTests(unittest.TestCase):
    def setUp(self):
        cc.reset()

    def test_report_is_cleaned_and_shown(self):
        answer = cc.record_report('cam3', dict(REPORT))
        self.assertEqual(answer, {'zoom': None, 'zoom_seq': cc._SEQ_BASE})
        r = cc.get_reports()['cam3']
        self.assertEqual((r['battery'], r['temp_c'], r['mode'], r['warning']), (78, 36.5, 'fixed', ''))
        for bad in ({'battery': 150}, {'temp_c': 'hot'}, {'thermal': 'boiling'}, {'charging': 'yes'},
                    {'zoom_min': 5, 'zoom_max': 2}, 'text'):
            with self.assertRaises(ValueError):
                cc.clean_report(bad)

    def test_warnings(self):
        cc.record_report('cam1', dict(REPORT, battery=15, thermal='severe'))
        w = cc.get_reports()['cam1']['warning']
        self.assertIn('overheating', w)
        self.assertIn('battery low', w)
        cc.record_report('cam1', dict(REPORT, battery=15, charging=True, temp_c=44))
        w = cc.get_reports()['cam1']['warning']
        self.assertNotIn('battery', w)
        self.assertIn('getting hot', w)

    def test_request_numbers_grow_across_restarts(self):
        self.assertAlmostEqual(cc._SEQ_BASE, time.time() - 1_700_000_000, delta=3600)  # time based, not 0
        self.assertLess(cc._SEQ_BASE + 10_000, 2**31 - 1)    # fits a Kotlin Int

    def test_stale_reports_disappear(self):
        cc.record_report('cam2', dict(REPORT))
        with patch.object(cc.time, 'time', return_value=time.time() + cc.REPORT_STALE + 1):
            self.assertNotIn('cam2', cc.get_reports())

    def test_zoom_requests_steps_clamp_and_wide(self):
        with self.assertRaises(ValueError):
            cc.request_zoom('cam3', step=1)  # no report yet
        cc.record_report('cam3', dict(REPORT, zoom=1.0))
        self.assertEqual(cc.request_zoom('cam3', step=1), 1.25)
        self.assertEqual(cc.request_zoom('cam3', step=1), 1.56)   # builds on the request just made
        self.assertEqual(cc.request_zoom('cam3', zoom=50), 10.0)  # clamped to the phone's range
        self.assertEqual(cc.request_zoom('cam3', wide=True), 0.6)
        with self.assertRaises(ValueError):
            cc.request_zoom('cam3', step=2)
        self.assertEqual(cc.record_report('cam3', dict(REPORT)), {'zoom': 0.6, 'zoom_seq': cc._SEQ_BASE + 4})
        cc.record_report('cam4', dict(REPORT, remote_zoom=False))
        with self.assertRaises(ValueError):
            cc.request_zoom('cam4', step=1)

    def test_operator_zoom_cap_applies_to_steps_and_absolute_targets(self):
        cc.record_report('cam3', dict(REPORT, zoom=1.5))
        self.assertEqual(cc.request_zoom('cam3', step=1, ceiling=1.6), 1.6)
        self.assertEqual(cc.request_zoom('cam3', zoom=8, ceiling=2), 2)
        with self.assertRaises(ValueError):
            cc.request_zoom('cam3', wide=True, ceiling=.5)

    def test_long_poll_answers_at_once_on_zoom_and_times_out_otherwise(self):
        cc.record_report('cam3', dict(REPORT, zoom=1.0))
        t0 = time.monotonic()
        b = cc._SEQ_BASE
        self.assertEqual(cc.record_report('cam3', dict(REPORT, wait=True, zoom_seq=b), hold=0.3)['zoom_seq'], b)
        self.assertGreaterEqual(time.monotonic() - t0, 0.25)  # nothing new: held until timeout
        result = {}
        thread = threading.Thread(target=lambda: result.update(cc.record_report('cam3', dict(REPORT, wait=True, zoom_seq=b), hold=5)))
        thread.start(); time.sleep(0.2)
        t1 = time.monotonic()
        cc.request_zoom('cam3', zoom=2.0)
        thread.join(2)
        self.assertLess(time.monotonic() - t1, 1.0)  # woke up immediately
        self.assertEqual(result, {'zoom': 2.0, 'zoom_seq': b + 1})
        # a phone that already has the newest request gets nothing new without waiting forever
        self.assertEqual(cc.record_report('cam3', dict(REPORT, wait=True, zoom_seq=b + 1), hold=0.1)['zoom_seq'], b + 1)


class PhoneActionTests(unittest.TestCase):
    def setUp(self):
        cc.reset()
        self.phone = dict(REPORT, mode='gimbal', control_session='phone-A', stream='stopped',
                          gimbal='disconnected', tracking=False)
        cc.record_report('cam1', self.phone)

    def test_app_restart_keeps_the_pitch_still_and_drops_requests(self):
        jpeg = b'\xff\xd8' + b'0' * 64 + b'\xff\xd9'
        with patch.object(cc, '_stills', {'cam1': {'jpeg': jpeg, 'at': time.time(), 'heading': None, 'fov': None}}), \
                patch.object(cc, '_zoom_requests', {'cam1': {'zoom': 2.0, 'seq': 5, 'at': time.time()}}):
            cc.record_report('cam1', dict(self.phone, control_session='after-restart'))
            self.assertIn('cam1', cc._stills)
            self.assertNotIn('cam1', cc._zoom_requests)

    def test_slot_limits_are_enforced_with_ordinary_commands(self):
        phone = dict(self.phone, gimbal='ready', tracking=True, zoom=4.0, zoom_min=0.6, zoom_max=10.0, remote_zoom=True)
        answer = cc.record_report('cam1', phone, stored=lambda: cc.enforce('cam1', ceiling=2.0, stationary=True))
        self.assertEqual(answer['zoom'], 2.0)
        self.assertEqual(answer['action']['name'], 'stop_tracking')
        # Within the limits nothing is sent.
        cc.reset()
        calm = dict(phone, zoom=1.5, tracking=False)
        answer = cc.record_report('cam1', calm, stored=lambda: cc.enforce('cam1', ceiling=2.0, stationary=True))
        self.assertIsNone(answer['zoom'])
        self.assertNotIn('action', answer)
        # A phone whose gimbal controls the zoom is left alone.
        cc.reset()
        answer = cc.record_report('cam1', dict(phone, remote_zoom=False, tracking=False),
                                  stored=lambda: cc.enforce('cam1', ceiling=2.0))
        self.assertIsNone(answer['zoom'])

    def test_multiline_inference_error_survives_report_cleanup(self):
        report = cc.clean_report({"detector_problem": "Inference failed\nUnexpected output"})
        self.assertEqual(report["detector_problem"], "Inference failed Unexpected output")

    def test_touchline_only_offers_implemented_actions(self):
        for state, actions in (("ready", ["start_stream", "start_tracking"]),
                               ("disconnected", ["start_stream"])):
            cc.record_report("cam1", dict(self.phone, app="touchline 0.1.0", gimbal=state))
            self.assertEqual(cc.get_reports()["cam1"]["control"]["actions"], actions)

    def test_iphone_app_is_recognised_by_its_old_and_new_name(self):
        for app in ("touchline 0.1.0", "matchday-camera-ios 1.0.0"):
            cc.record_report("cam1", dict(self.phone, app=app, gimbal="ready"))
            self.assertEqual(cc.get_reports()["cam1"]["control"]["actions"], ["start_stream", "start_tracking"])
        for app in ("matchday-camera 1.0.0", "touchlinex 1", None):
            self.assertFalse(cc.is_iphone_app(app))

    def test_all_actions_require_confirmation_and_use_reported_state(self):
        for action, update in [
            ('connect_gimbal', {'gimbal': 'ready'}), ('start_tracking', {'tracking': True}),
            ('start_stream', {'stream': 'live'}), ('stop_stream', {'stream': 'stopped'}),
            ('stop_tracking', {'tracking': False}), ('disconnect_gimbal', {'gimbal': 'disconnected'})
        ]:
            cc.request_action('cam1', action)
            with self.assertRaises(ValueError):
                cc.request_action('cam1', action)
            sent = cc.record_report('cam1', self.phone)['action']
            self.assertEqual(sent['name'], action)
            self.assertEqual(cc.record_report('cam1', self.phone)['action']['id'], sent['id'])
            self.phone['action_ack'] = sent['id']
            self.assertNotIn('action', cc.record_report('cam1', self.phone))
            self.assertEqual(cc.get_reports()['cam1']['control']['pending'], action)
            self.phone.update(update)
            cc.record_report('cam1', self.phone)
            self.assertNotIn('pending', cc.get_reports()['cam1']['control'])

    def test_mode_session_expiry_and_failure(self):
        cc.record_report('cam1', dict(self.phone, gimbal_error='disconnected (status 133)'))
        self.assertEqual(cc.get_reports()['cam1']['control']['gimbal_error'], 'disconnected (status 133)')
        with self.assertRaises(ValueError):
            cc.request_action('cam1', 'start_tracking')
        cc.request_action('cam1', 'start_stream')
        self.assertNotIn('action', cc.record_report('cam1', self.phone, config=lambda: {'mode':'fixed'}))
        self.phone['control_session'] = 'new-link'
        self.assertNotIn('action', cc.record_report('cam1', self.phone))
        cc.request_action('cam1', 'connect_gimbal')
        with patch.object(cc.time, 'monotonic', return_value=time.monotonic() + cc.CONTROL_TTL + 1):
            self.assertNotIn('action', cc.record_report('cam1', self.phone))
            self.assertIn('error', cc.get_reports()['cam1']['control'])
        cc.record_report('cam1', dict(self.phone, control_session='replacement'))
        cc.record_report('cam1', self.phone)
        cc.request_action('cam1', 'connect_gimbal')
        sent = cc.record_report('cam1', self.phone)['action']
        cc.record_report('cam1', dict(self.phone, action_ack=sent['id'], action_error='Bluetooth is off'))
        self.assertEqual(cc.get_reports()['cam1']['control']['error'], 'Bluetooth is off')
        with patch.object(cc.time, 'time', return_value=time.time() + cc.CONTROL_TTL + 1):
            with self.assertRaises(ValueError):
                cc.request_action('cam1', 'start_stream')
        for phone in (dict(REPORT), dict(self.phone, mode='fixed'), dict(self.phone, control_session=None)):
            cc.record_report('cam1', phone)
            with self.assertRaises(ValueError):
                cc.request_action('cam1', 'start_stream')

    def test_action_route_requires_operator_and_tracking_mount(self):
        import app as a
        client = a.app.test_client()
        with patch.dict(a.app.config, OPERATOR_USER='operator', OPERATOR_PASSWORD='test'):
            url = '/api/cameras/cam1/action'
            body = {'action': 'start_stream'}
            self.assertEqual(client.post(url, json=body).status_code, 401)
            with patch.object(a, 'phone_config', return_value={'mode':'fixed'}):
                self.assertEqual(client.post(url, json=body, auth=('operator','test')).status_code, 400)
            with patch.object(a, 'phone_config', return_value={'mode':'gimbal'}):
                self.assertEqual(client.post(url, json=body, auth=('operator','test')).status_code, 202)


class TallyLongPollTests(unittest.TestCase):
    def setUp(self):
        cc.reset()

    def test_tally_is_answered_and_wakes_a_waiting_phone(self):
        tally = {'word': ''}
        b = cc._SEQ_BASE
        self.assertEqual(cc.record_report('cam3', dict(REPORT), tally=lambda: tally['word'])['tally'], '')
        result = {}
        thread = threading.Thread(target=lambda: result.update(
            cc.record_report('cam3', dict(REPORT, wait=True, zoom_seq=b, tally=''), hold=5, tally=lambda: tally['word'])))
        thread.start(); time.sleep(0.2)
        t0 = time.monotonic()
        tally['word'] = 'live'  # operator cut to this camera
        thread.join(3)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertEqual(result, {'zoom': None, 'zoom_seq': b, 'tally': 'live'})
        # same tally as the phone has: waits for the timeout
        t1 = time.monotonic()
        cc.record_report('cam3', dict(REPORT, wait=True, zoom_seq=b, tally='live'), hold=0.6, tally=lambda: 'live')
        self.assertGreaterEqual(time.monotonic() - t1, 0.55)

    def test_phone_without_tally_and_broken_tally_do_not_wake(self):
        b = cc._SEQ_BASE
        t0 = time.monotonic()
        answer = cc.record_report('cam3', dict(REPORT, wait=True, zoom_seq=b), hold=0.6, tally=lambda: 'live')
        self.assertGreaterEqual(time.monotonic() - t0, 0.55)  # older app sends no tally: only zoom wakes it
        self.assertEqual(answer['tally'], 'live')
        def broken():
            raise RuntimeError('status hiccup')
        self.assertNotIn('tally', cc.record_report('cam3', dict(REPORT), tally=broken))


class ConfigLongPollTests(unittest.TestCase):
    def setUp(self):
        cc.reset()

    def test_config_is_sent_and_a_change_wakes_the_phone(self):
        cfg = {'mode': 'gimbal', 'width': 1920, 'height': 1080, 'kbps': 6000, 'fps': 30, 'latency_ms': 300}
        b = cc._SEQ_BASE
        first = cc.record_report('cam1', dict(REPORT), config=lambda: dict(cfg))
        self.assertEqual(first['config'], cfg)
        key = first['config_key']
        # same config known: the phone waits
        t0 = time.monotonic()
        cc.record_report('cam1', dict(REPORT, wait=True, zoom_seq=b, config_key=key), hold=0.6, config=lambda: dict(cfg))
        self.assertGreaterEqual(time.monotonic() - t0, 0.55)
        # operator switches the mount to fixed: answered within the 0.5 s check
        result = {}
        thread = threading.Thread(target=lambda: result.update(cc.record_report(
            'cam1', dict(REPORT, wait=True, zoom_seq=b, config_key=key), hold=5, config=lambda: dict(cfg))))
        thread.start(); time.sleep(0.2)
        t1 = time.monotonic()
        cfg['mode'] = 'fixed'
        thread.join(3)
        self.assertLess(time.monotonic() - t1, 1.5)
        self.assertEqual(result['config']['mode'], 'fixed')
        self.assertNotEqual(result['config_key'], key)

    def test_phone_without_config_key_gets_it_at_once(self):
        t0 = time.monotonic()
        r = cc.record_report('cam1', dict(REPORT, wait=True, zoom_seq=cc._SEQ_BASE), hold=5, config=lambda: {'mode': 'fixed'})
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(r['config'], {'mode': 'fixed'})


class CameraReportApiTests(unittest.TestCase):
    def setUp(self):
        import app as a
        self.a = a
        self.enterContext(patch.object(a.falcon_cameras, '_assigned', {}))
        cc.reset()
        a.app.config['OPERATOR_PASSWORD'] = 'pw'
        self.client = a.app.test_client()

    def test_touchline_recording_upload_is_kept_per_session(self):
        import tempfile, pathlib
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, folder, True)
        for target, value in ((self.a, 'secret'),):
            patcher = patch.object(target, 'camera_password', return_value=value)
            patcher.start(); self.addCleanup(patcher.stop)
        patcher = patch.object(self.a.recordings, 'RECORDINGS_DIR', folder)
        patcher.start(); self.addCleanup(patcher.stop)
        head = {'X-Camera-Password': 'secret', 'X-Recording-Session': '2026-11-29T10-00-00.000Z-ABC',
                'X-Recording-File': 'wide-0001-123.mov'}
        send = lambda headers, data=b'movie' * 1000: self.client.post(
            '/api/camera-report/cam3/recording', data=data, headers=headers, content_type='application/octet-stream')
        r = send(head)
        self.assertEqual((r.status_code, r.get_json()['bytes']), (200, 5000))
        kept = folder / 'touchline' / 'cam3' / head['X-Recording-Session'] / 'wide-0001-123.mov'
        self.assertEqual(kept.read_bytes(), b'movie' * 1000)
        self.assertEqual([p.name for p in kept.parent.iterdir()], ['wide-0001-123.mov'])
        self.assertEqual(send(dict(head, **{'X-Recording-File': 'session.jsonl'}), b'{}\n').status_code, 200)
        self.assertEqual(send(dict(head, **{'X-Camera-Password': 'wrong'})).status_code, 401)
        self.assertEqual(send(dict(head, **{'X-Recording-File': '../evil.mov'})).status_code, 400)
        self.assertEqual(send(dict(head, **{'X-Recording-Session': '..'})).status_code, 400)
        self.assertEqual(send(dict(head, **{'X-Recording-File': 'run.sh'})).status_code, 400)
        self.assertEqual(send(head, b'').status_code, 413)

    def test_touchline_still_round_trip(self):
        patcher = patch.object(self.a, 'camera_password', return_value='secret')
        patcher.start(); self.addCleanup(patcher.stop)
        self.a.app.config['OPERATOR_USER'] = 'operator'
        auth = {'Authorization': 'Basic ' + __import__('base64').b64encode(b'operator:pw').decode()}
        jpeg = b'\xff\xd8' + b'x' * 100
        send = lambda **kw: self.client.post('/api/camera-report/cam3/still', data=kw.pop('data', jpeg),
                                             content_type='image/jpeg', **kw)
        self.assertEqual(send().status_code, 401)
        phone = {'X-Camera-Password': 'secret', 'X-Heading-Deg': '-12.5', 'X-Fov-Deg': '106.2', 'X-Pitch-Mount': '12345'}
        self.assertEqual(send(data=b'not a picture', headers=phone).status_code, 400)
        self.assertEqual(send(data=b'\xff\xd8' + b'x' * cc.STILL_MAX, headers=phone).status_code, 413)
        self.assertEqual(self.client.get('/api/cameras/cam3/still', headers=auth).status_code, 404)
        self.assertEqual(send(headers=phone).status_code, 200)
        self.assertEqual(self.client.get('/api/cameras/cam3/still').status_code, 401)
        r = self.client.get('/api/cameras/cam3/still', headers=auth)
        self.assertEqual((r.status_code, r.data, r.mimetype), (200, jpeg, 'image/jpeg'))
        self.assertEqual((r.headers['X-Heading-Deg'], r.headers['X-Fov-Deg']), ('-12.50', '106.20'))
        self.assertEqual(r.headers['X-Pitch-Mount'], '12345')
        # A direction that is no number is dropped; the picture is still kept.
        self.assertEqual(send(headers=dict(phone, **{'X-Heading-Deg': 'nan'})).status_code, 200)
        self.assertNotIn('X-Heading-Deg', self.client.get('/api/cameras/cam3/still', headers=auth).headers)
        cc._stills['cam3']['at'] -= cc.REPORT_STALE + 1
        self.assertEqual(self.client.get('/api/cameras/cam3/still', headers=auth).status_code, 404)

    def test_report_needs_no_login_but_zoom_does(self):
        patcher = patch.object(self.a, 'camera_password', return_value='')
        patcher.start(); self.addCleanup(patcher.stop)
        self.a.app.config['OPERATOR_USER'] = 'operator'
        r = self.client.post('/api/camera-report/cam3', json=dict(REPORT))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()['zoom_seq'], cc._SEQ_BASE)
        self.assertEqual(self.client.post('/api/camera-report/cam9', json=dict(REPORT)).status_code, 404)
        self.assertEqual(self.client.post('/api/camera-report/cam3', json={'battery': 500}).status_code, 400)
        self.assertEqual(self.client.post('/api/cameras/cam3/zoom', json={'step': 1}).status_code, 401)
        auth = {'Authorization': 'Basic ' + __import__('base64').b64encode(b'operator:pw').decode()}
        r = self.client.post('/api/cameras/cam3/zoom', json={'step': 1}, headers=auth)
        self.assertEqual((r.status_code, r.get_json()['zoom']), (200, 0.75))
        status = self.client.get('/api/status', headers=auth).get_json()
        self.assertEqual(status['camera_reports']['cam3']['zoom_target'], 0.75)
        self.assertEqual(self.client.post('/api/camera-report/cam3', json=dict(REPORT)).get_json()['tally'], '')
        cfg = self.client.post('/api/camera-report/cam3', json=dict(REPORT)).get_json()['config']
        self.assertEqual(set(cfg), {'mode', 'width', 'height', 'kbps', 'fps', 'latency_ms'})
        with patch.object(self.a, 'get_cameras', return_value=[{'id': 'cam3', 'mount': 'tracking', 'latency_ms': 500,
                                                                  'recommended': {'size': '1280x720', 'fps': 30, 'kbps': 1800}}]):
            self.assertEqual(self.a.phone_config('cam3'), {'mode': 'gimbal', 'width': 1280, 'height': 720, 'kbps': 1800,
                                                           'fps': 30, 'latency_ms': 500})

    def test_settings_changed_in_the_app_reach_the_dashboard(self):
        cams = [{'id': 'cam3', 'mount': 'fixed', 'quality': '1080p', 'latency_ms': 300,
                 'recommended': {'size': '1920x1080', 'fps': 30, 'kbps': 6000}}]
        with patch.object(self.a, 'get_cameras', return_value=cams), \
                patch.object(self.a, 'set_camera_info', return_value=(True, 'Camera saved')) as sci:
            self.a.apply_phone_settings('cam3', {'mode': 'gimbal', 'width': 1280, 'height': 720, 'kbps': 1800,
                                                 'latency_ms': 500})
            sci.assert_called_once_with('cam3', mount='tracking', quality='720p-low', latency_ms=500)
            sci.reset_mock()
            # nothing new: nothing saved; unknown size: quality left alone
            self.a.apply_phone_settings('cam3', {'mode': 'fixed', 'width': 1920, 'height': 1080, 'kbps': 6000,
                                                 'latency_ms': 300})
            self.a.apply_phone_settings('cam3', {'mode': 'fixed', 'width': 1000, 'height': 1000, 'kbps': 6000,
                                                 'latency_ms': 300})
            sci.assert_not_called()
            self.a.apply_phone_settings('cam3', {'mode': 'reporter', 'latency_ms': 99999})
            sci.assert_called_once_with('cam3', mount='handheld', latency_ms=2000)

    def test_quality_for(self):
        from media_engine import quality_for
        self.assertEqual(quality_for(1280, 720, 3000), '720p')
        self.assertEqual(quality_for(1280, 720, 2000), '720p-low')
        self.assertEqual(quality_for(3840, 2160, 10000), '2160p')
        self.assertIsNone(quality_for(1000, 1000, 1000))

    def test_camera_password_is_required_when_set(self):
        with patch.object(self.a, 'camera_password', return_value='secret'):
            self.assertEqual(self.client.post('/api/camera-report/cam3', json=dict(REPORT)).status_code, 401)
            r = self.client.post('/api/camera-report/cam3', json=dict(REPORT), headers={'X-Camera-Password': 'secret'})
            self.assertEqual(r.status_code, 200)


if __name__ == '__main__':
    unittest.main()


class TouchlineTuningTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        cc.reset()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / 'camera-tuning.json'
        patcher = patch.object(cc, 'TUNING_FILE', self.file)
        patcher.start(); self.addCleanup(patcher.stop)

    def test_chosen_model_reaches_the_phone_and_survives_a_restart(self):
        report = dict(REPORT, wait=True, zoom_seq=cc._SEQ_BASE, tuning_key='', models=['yolo26s', 'yolov5nu-1280'])
        first = cc.record_report('cam3', report)
        self.assertNotIn('detector', first)                      # nothing chosen: the phone keeps its own config
        self.assertEqual(cc.get_reports()['cam3']['models'], ['yolo26s', 'yolov5nu-1280'])
        cc.set_detector('cam3', 'yolov5nu-1280')
        t0 = time.monotonic()
        answer = cc.record_report('cam3', dict(report, tuning_key=first['tuning_key']), hold=5)
        self.assertLess(time.monotonic() - t0, 0.5)              # the new choice answers the waiting phone at once
        self.assertEqual(answer['detector'], 'yolov5nu-1280')
        self.assertNotEqual(answer['tuning_key'], first['tuning_key'])
        cc.set_tuning('cam3', {'analysis_hz': 4})
        cc.load_tuning(self.file)
        self.assertEqual(cc.get_detector('cam3'), 'yolov5nu-1280')
        self.assertEqual(cc.get_tuning('cam3'), {'analysis_hz': 4})
        cc.set_detector('cam3', '')                               # the phone's built-in detector
        self.assertEqual(cc.record_report('cam3', report)['detector'], '')
        cc.set_detector('cam3', None)
        self.assertNotIn('detector', cc.record_report('cam3', report))

    def test_model_must_be_one_the_phone_has(self):
        cc.record_report('cam3', dict(REPORT, models=['yolo26s']))
        with self.assertRaises(ValueError):
            cc.set_detector('cam3', 'missing')
        with self.assertRaises(ValueError):
            cc.set_detector('cam3', '../etc/passwd')

    def test_other_phones_never_see_tuning(self):
        cc.set_tuning('cam3', {'analysis_hz': 4})
        self.assertNotIn('tuning', cc.record_report('cam3', dict(REPORT)))

    def test_phone_gets_tuning_at_once_and_waits_when_current(self):
        cc.set_tuning('cam3', {'analysis_hz': 4, 'pan_dead_zone_deg': 2.5})
        report = dict(REPORT, wait=True, zoom_seq=cc._SEQ_BASE, tuning_key='')
        t0 = time.monotonic()
        answer = cc.record_report('cam3', report, hold=5)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(answer['tuning'], {'analysis_hz': 4, 'pan_dead_zone_deg': 2.5})
        t0 = time.monotonic()
        again = cc.record_report('cam3', dict(report, tuning_key=answer['tuning_key']), hold=0.4)
        self.assertGreaterEqual(time.monotonic() - t0, 0.35)
        self.assertEqual(again['tuning_key'], answer['tuning_key'])

    def test_change_wakes_the_waiting_phone(self):
        first = cc.record_report('cam3', dict(REPORT, tuning_key=''))
        result = {}
        waiting = threading.Thread(target=lambda: result.update(cc.record_report(
            'cam3', dict(REPORT, wait=True, zoom_seq=cc._SEQ_BASE, tuning_key=first['tuning_key']), hold=5)))
        t0 = time.monotonic()
        waiting.start()
        time.sleep(0.2)
        cc.set_tuning('cam3', {'analysis_hz': 1})
        waiting.join(3)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertEqual(result['tuning'], {'analysis_hz': 1})

    def test_merge_remove_validate_and_survive_restart(self):
        cc.set_tuning('cam3', {'analysis_hz': 4, 'step_degrees': 3})
        self.assertEqual(cc.set_tuning('cam3', {'step_degrees': None}), {'analysis_hz': 4})
        for bad in ({'Analysis': 1}, {'analysis_hz': 'fast'}, {'analysis_hz': float('nan')}, {'x': True}, [1],
                    {f'n{i}': i for i in range(cc.TUNING_MAX + 1)}):
            with self.assertRaises(ValueError):
                cc.set_tuning('cam3', bad)
        self.assertEqual(cc.get_tuning('cam3'), {'analysis_hz': 4})
        cc.reset()
        self.assertEqual(cc.get_tuning('cam3'), {})
        cc.load_tuning(self.file)
        self.assertEqual(cc.get_tuning('cam3'), {'analysis_hz': 4})
        self.file.write_text('not json')
        cc.load_tuning(self.file)
        self.assertEqual(cc.get_tuning('cam3'), {})

    def test_phone_reports_applied_values_and_quality(self):
        cc.record_report('cam3', dict(REPORT, tuning_key='', tuning_active={'analysis_hz': 4},
                                      quality={'play_in_frame': 0.82, 'reversals_per_min': 3}))
        shown = cc.get_reports()['cam3']
        self.assertEqual(shown['tuning_active'], {'analysis_hz': 4})
        self.assertEqual(shown['quality']['play_in_frame'], 0.82)
        with self.assertRaises(ValueError):
            cc.clean_report(dict(REPORT, quality={'play_in_frame': 'good'}))

    def test_operator_api(self):
        import app as a
        a.app.config['OPERATOR_PASSWORD'] = 'pw'
        a.app.config['OPERATOR_USER'] = 'operator'
        client = a.app.test_client()
        self.assertEqual(client.post('/api/cameras/cam3/tuning', json={'analysis_hz': 4}).status_code, 401)
        auth = {'Authorization': 'Basic ' + __import__('base64').b64encode(b'operator:pw').decode()}
        r = client.post('/api/cameras/cam3/tuning', json={'analysis_hz': 4}, headers=auth)
        self.assertEqual((r.status_code, r.get_json()['tuning']), (200, {'analysis_hz': 4}))
        self.assertEqual(client.get('/api/cameras/cam3/tuning', headers=auth).get_json()['tuning'], {'analysis_hz': 4})
        self.assertEqual(client.post('/api/cameras/cam3/tuning', json={'analysis_hz': 'x'}, headers=auth).status_code, 400)
        self.assertEqual(client.post('/api/cameras/cam9/tuning', json={'a': 1}, headers=auth).status_code, 404)
