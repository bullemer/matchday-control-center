"""A camera slot fed by an XbotGo Falcon directly (no phone): assignment, lifecycle, API, setup."""
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import base64

from test_control import a, m

import falcon
import falcon_bridge
import falcon_cameras as fc
import falcon_setup

# No real Score67 FIFO feeder in unit tests: it could write into a running app's encoder pipe.
_overlay_feeder_patch = patch('media_engine.OverlayFeeder')


def setUpModule():
    _overlay_feeder_patch.start()


def tearDownModule():
    _overlay_feeder_patch.stop()


FALCON_A, FALCON_B = "Xbt-F-1a2b3c", "Xbt-F-00ff00"


class FakeCamera:
    """Stands in for falcon_bridge.FalconCamera: no network."""
    made = []

    def __init__(self, cam, fid, host, quality, publish, find=None, on_change=None):
        self.cam, self.fid, self.host, self.quality, self.publish = cam, fid, host, quality, publish
        self.started = self.stopped = False
        self.modes = []
        FakeCamera.made.append(self)

    def start(self): self.started = True
    def stop(self): self.stopped = True
    def join(self, timeout): pass
    def status(self): return {"state": "live", "text": "", "kbps": 6000, "fps": 30, "mode": 11, "modes": [11, 3]}
    def set_quality(self, quality): self.quality = quality
    def set_mode(self, mode):
        self.modes.append(mode)
        return True, "Mode set"


class Isolated(unittest.TestCase):
    """Every test gets its own settings file and no real connections."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for target, name, value in ((fc, 'SETTING', Path(tmp.name) / 'falcon-cameras.json'),
                                    (falcon_bridge, 'FalconCamera', FakeCamera)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        fc.reset_for_tests()
        self.addCleanup(fc.reset_for_tests)
        FakeCamera.made = []


class AssignmentTests(Isolated):
    def test_assign_save_and_reload(self):
        self.assertEqual(fc.assign('cam3', 'Xbt-F-1A2B3C', host='10.42.0.17', cameras=m.CAMERA_IDS), (True, f"{FALCON_A} is now this camera"))
        fc.reset_for_tests()   # as after a restart
        self.assertEqual(fc.assigned('cam3'), {"id": FALCON_A, "host": "10.42.0.17", "quality": falcon.DEFAULT_QUALITY})
        self.assertIsNone(fc.assigned('cam1'))

    def test_a_falcon_serves_one_slot(self):
        fc.assign('cam3', FALCON_A)
        fc.assign('cam1', FALCON_A)
        self.assertEqual(list(fc.assigned()), ['cam1'])

    def test_invalid_input_is_refused(self):
        self.assertFalse(fc.assign('cam9', FALCON_A, cameras=m.CAMERA_IDS)[0])
        self.assertFalse(fc.assign('cam1', 'Falcon')[0])
        self.assertFalse(fc.assign('cam1', FALCON_A, quality='8k')[0])
        self.assertFalse(fc.remove('cam1')[0])
        self.assertFalse(fc.set_quality('cam1', '720p-3')[0])
        self.assertFalse(fc.set_mode('cam1', 11)[0])

    def test_a_damaged_settings_file_is_ignored(self):
        fc.SETTING.parent.mkdir(parents=True, exist_ok=True)
        fc.SETTING.write_text('{"cam1": {"id": "nonsense"}, "cam2": {"id": "Xbt-F-00FF00", "quality": "x"}, "cam3": 5}')
        self.assertEqual(fc.assigned(), {"cam2": {"id": FALCON_B, "host": "", "quality": falcon.DEFAULT_QUALITY}})


class LifecycleTests(Isolated):
    publish = staticmethod(lambda cam: ("127.0.0.1", 8890, f"publish:{cam}", ""))

    def test_connections_follow_the_assignment_and_the_media_server(self):
        fc.assign('cam3', FALCON_A, host='10.42.0.17')
        fc.sync(False, self.publish)
        self.assertEqual(FakeCamera.made, [])                    # no media server: nothing to publish to
        fc.sync(True, self.publish)
        fc.sync(True, self.publish)
        self.assertEqual(len(FakeCamera.made), 1)                 # started once
        cam = FakeCamera.made[0]
        self.assertEqual((cam.cam, cam.fid, cam.host, cam.publish, cam.started),
                         ('cam3', FALCON_A, '10.42.0.17', ("127.0.0.1", 8890, "publish:cam3", ""), True))
        fc.sync(False, self.publish)                              # media server gone
        self.assertTrue(cam.stopped)
        fc.sync(True, self.publish)
        fc.remove('cam3')
        self.assertTrue(FakeCamera.made[1].stopped)
        self.assertEqual(fc.status(), {})

    def test_a_new_address_is_remembered(self):
        fc.assign('cam3', FALCON_A, host='10.42.0.17')
        fc.sync(True, self.publish)
        FakeCamera.made[0].host = '10.42.0.99'                    # found again after its address changed
        fc.sync(True, self.publish)
        self.assertEqual(fc.assigned('cam3')['host'], '10.42.0.99')

    def test_quality_and_mode_reach_the_running_connection(self):
        fc.assign('cam3', FALCON_A)
        fc.sync(True, self.publish)
        self.assertTrue(fc.set_quality('cam3', '720p-3')[0])
        self.assertEqual((FakeCamera.made[0].quality, fc.assigned('cam3')['quality']), ('720p-3', '720p-3'))
        self.assertTrue(fc.set_mode('cam3', 3)[0])
        self.assertEqual(FakeCamera.made[0].modes, [3])
        status = fc.status()['cam3']
        self.assertEqual((status['state'], status['mode_label'], status['quality_label']), ('live', 'Football 11v11', '720p · 3 Mbit/s'))

    def test_another_falcon_in_the_slot_replaces_the_connection(self):
        fc.assign('cam3', FALCON_A)
        fc.sync(True, self.publish)
        fc.assign('cam3', FALCON_B)
        fc.sync(True, self.publish)
        self.assertTrue(FakeCamera.made[0].stopped)
        self.assertEqual(FakeCamera.made[1].fid, FALCON_B)

    def test_the_slot_publishes_with_its_srt_passphrase(self):
        with patch.dict(m._camera_info, {'cam3': {**m._default_camera('cam3'), 'encrypt': True, 'passphrase': 'abcdefghij1234'}}):
            self.assertEqual(m._falcon_publish('cam3'), ("127.0.0.1", m.SRT_PORT, "publish:cam3", "abcdefghij1234"))
        with patch.dict(m._camera_info, {'cam3': m._default_camera('cam3')}):
            self.assertEqual(m._falcon_publish('cam3')[3], "")

    def test_local_networks_skip_containers_and_vpns(self):
        fake = ('[{"ifname":"lo","addr_info":[{"local":"127.0.0.1","prefixlen":8}]},'
                '{"ifname":"wlp0s20f3","addr_info":[{"local":"192.168.1.20","prefixlen":24}]},'
                '{"ifname":"br-ea8e64","addr_info":[{"local":"172.18.0.1","prefixlen":16}]},'
                '{"ifname":"tailscale0","addr_info":[{"local":"100.66.1.2","prefixlen":32}]},'
                '{"ifname":"eno1","addr_info":[{"local":"10.0.0.5","prefixlen":8}]}]')
        with patch.object(fc.subprocess, 'run') as run:
            run.return_value.stdout = fake
            self.assertEqual(fc.local_networks(), ['192.168.1.20/24'])   # a /8 is too large to search


class FalconApiTests(Isolated):
    def setUp(self):
        super().setUp()
        a.app.config['OPERATOR_PASSWORD'] = 'test'
        self.client = a.app.test_client()
        self.headers = {'Authorization': 'Basic ' + base64.b64encode(b'operator:test').decode()}

    def post(self, url, body):
        return self.client.post(url, json=body, headers=self.headers)

    def test_assign_set_and_remove_over_the_api(self):
        r = self.post('/api/cameras/cam3/falcon', {"id": FALCON_A, "host": "10.42.0.17"})
        self.assertEqual(r.status_code, 200)
        cam3 = next(c for c in r.get_json()['cameras'] if c['id'] == 'cam3')
        self.assertEqual(cam3['falcon']['id'], FALCON_A)
        self.assertEqual(r.get_json()['falcons']['cam3']['state'], 'off')
        fc.sync(True, LifecycleTests.publish)
        self.assertEqual(self.post('/api/cameras/cam3/falcon', {"quality": "720p-3"}).status_code, 200)
        self.assertEqual(self.post('/api/cameras/cam3/falcon', {"mode": 3}).status_code, 200)
        self.assertEqual(self.post('/api/cameras/cam3/falcon', {"mode": "3"}).status_code, 400)
        self.assertEqual(self.post('/api/cameras/cam3/falcon', {}).status_code, 400)
        self.assertEqual(self.post('/api/cameras/cam9/falcon', {"id": FALCON_A}).status_code, 404)
        status = self.client.get('/api/status', headers=self.headers).get_json()
        self.assertEqual(status['falcons']['cam3']['id'], FALCON_A)
        self.assertEqual(self.post('/api/cameras/cam3/falcon', {"remove": True}).status_code, 200)
        self.assertEqual(self.client.get('/api/status', headers=self.headers).get_json()['falcons'], {})

    def test_the_api_needs_the_login(self):
        self.assertEqual(self.client.get('/api/falcon/find').status_code, 401)
        self.assertEqual(self.client.post('/api/cameras/cam3/falcon', json={"id": FALCON_A}).status_code, 401)

    def test_find_lists_falcons_with_their_slot(self):
        fc.assign('cam3', FALCON_A)
        found = [{"host": "10.42.0.17", "id": FALCON_A, "firmware": "6.2.1"}, {"host": "10.42.0.18", "id": FALCON_B, "firmware": "6.2.1"}]
        with patch.object(falcon_bridge, 'discover', return_value=found), patch.object(falcon_bridge, 'available', return_value=None):
            data = self.client.get('/api/falcon/find', headers=self.headers).get_json()
        self.assertEqual([(f['id'], f['camera']) for f in data['falcons']], [(FALCON_A, 'cam3'), (FALCON_B, None)])

    def test_missing_library_is_reported(self):
        with patch.object(falcon_bridge, 'available', return_value="libsrt is missing"):
            r = self.client.get('/api/falcon/find', headers=self.headers)
        self.assertEqual((r.status_code, r.get_json()['error']), (503, "libsrt is missing"))

    def test_setup_checks_its_input(self):
        with patch.object(falcon_bridge, 'available', return_value=None):
            r = self.post('/api/falcon/setup', {"id": FALCON_A, "route": "network", "host": "10.42.0.17", "ssid": "", "password": "x"})
            self.assertEqual((r.status_code, r.get_json()['error']), (400, "Enter the Wi-Fi name (at most 32 characters)"))
            r = self.post('/api/falcon/setup', {"id": FALCON_A, "route": "network", "host": "10.42.0.17", "ssid": "Pitch", "password": "short"})
            self.assertEqual(r.get_json()['error'], "A Wi-Fi password has 8 to 63 characters")


class FakeLink:
    """A Falcon's broker: answers the version request and the Wi-Fi request."""
    answers = {}
    sent = []

    def __init__(self, host, timeout=5):
        self.host = host

    def request(self, topic, answer_topic, payload, timeout=3):
        FakeLink.sent.append((self.host, topic, payload))
        return FakeLink.answers.get(topic)

    def close(self): pass


def version_answer(serial):
    return bytes((6, 2, 1, 10)) + serial.encode() + b"SERIAL0001" + b"\0" * 8


class SetupTests(unittest.TestCase):
    SERIAL = "0123456789abcdef"

    def setUp(self):
        self.fid = falcon.falcon_id(self.SERIAL)
        FakeLink.sent = []
        FakeLink.answers = {"AZR": version_answer(self.SERIAL), "ULWCR": b'{"success":true}'}
        p = patch.object(falcon_bridge, 'Link', FakeLink)
        p.start()
        self.addCleanup(p.stop)

    def test_over_the_network(self):
        self.assertEqual(falcon_setup.over_network(self.fid, '192.168.1.40', 'Pitch Wi-Fi', 'secret-password'),
                         (True, "The Falcon joined the Wi-Fi"))
        self.assertEqual(FakeLink.sent[-1], ('192.168.1.40', 'ULWCR', falcon.wifi_config('Pitch Wi-Fi', 'secret-password')))

    def test_another_device_at_that_address_gets_nothing(self):
        ok, text = falcon_setup.over_network(FALCON_A, '192.168.1.40', 'Pitch Wi-Fi', 'secret-password')
        self.assertFalse(ok)
        self.assertEqual([t for _, t, _ in FakeLink.sent], ['AZR'])       # no Wi-Fi password sent

    def test_refusal_names_both_causes(self):
        FakeLink.answers["ULWCR"] = b'{"error_code":"UC01","success":false}'
        ok, text = falcon_setup.over_network(self.fid, '192.168.1.40', 'Pitch Wi-Fi', 'secret-password')
        self.assertEqual((ok, text), (False, "The Falcon could not join: wrong password, or that Wi-Fi is not in range of the Falcon"))

    def test_no_answer_but_found_again_counts_as_joined(self):
        FakeLink.answers.pop("ULWCR")
        with patch.object(falcon_setup.time, 'sleep'), \
                patch.object(falcon_setup.falcon_cameras, 'find', return_value=[{"id": self.fid, "host": "10.42.0.17"}]):
            self.assertTrue(falcon_setup.over_network(self.fid, '192.168.1.40', 'Pitch Wi-Fi', 'secret-password')[0])

    def nmcli(self, devices, access_points=(), join_ok=True):
        calls = []

        def run(cmd, timeout=10):
            calls.append(cmd)
            if cmd[:6] == ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"][:6] and "wifi" not in cmd:
                return True, "\n".join(devices)
            if "802-11-wireless.mode" in cmd:
                return True, "ap" if cmd[-1] in access_points else "infrastructure"
            if cmd[1:4] == ["device", "wifi", "connect"]:
                return (True, "") if join_ok else (False, "Error: No network with SSID 'x' found.")
            return True, ""
        return calls, run

    def test_over_the_hotspot_joins_sends_and_returns(self):
        calls, run = self.nmcli(["wlan0:wifi:connected:Home Wi-Fi", "eno1:ethernet:connected:Wired"])
        with patch.object(falcon_setup, 'run_cmd', run):
            self.assertTrue(falcon_setup.over_hotspot(self.fid, 'Pitch Wi-Fi', 'secret-password')[0])
        join = next(c for c in calls if c[1:4] == ["device", "wifi", "connect"])
        self.assertEqual(join[4:7], [self.fid, "password", falcon.hotspot_password(self.fid)])
        self.assertEqual(FakeLink.sent[-1][0], falcon.HOTSPOT_HOST)
        self.assertEqual(calls[-2:], [["nmcli", "connection", "delete", falcon_setup.SETUP_PROFILE],
                                      ["nmcli", "connection", "up", "Home Wi-Fi", "ifname", "wlan0"]])

    def test_not_while_the_adapter_runs_the_dashboard_hotspot(self):
        calls, run = self.nmcli(["wlan0:wifi:connected:Matchday-Control-Hotspot"], access_points=("Matchday-Control-Hotspot",))
        with patch.object(falcon_setup, 'run_cmd', run):
            ok, text = falcon_setup.over_hotspot(self.fid, 'Pitch Wi-Fi', 'secret-password')
        self.assertFalse(ok)
        self.assertIn("Stop the hotspot", text)
        self.assertFalse(any(c[1:4] == ["device", "wifi", "connect"] for c in calls))

    def test_falcon_hotspot_out_of_range_restores_the_wifi(self):
        calls, run = self.nmcli(["wlan0:wifi:connected:Home Wi-Fi"], join_ok=False)
        with patch.object(falcon_setup, 'run_cmd', run):
            ok, text = falcon_setup.over_hotspot(self.fid, 'Pitch Wi-Fi', 'secret-password')
        self.assertEqual((ok, text), (False, f"Could not join the Falcon's hotspot {self.fid}: it is not in range"))
        self.assertEqual(calls[-1], ["nmcli", "connection", "up", "Home Wi-Fi", "ifname", "wlan0"])
        self.assertEqual(FakeLink.sent, [])

    def test_nearby_lists_falcon_hotspots_strongest_first(self):
        listing = "Home Wi-Fi:80\nXbt-F-00ff00:40\nXbt-F-1a2b3c:90\nXbt-F-00ff00:55\nXbt-Fake:99"
        with patch.object(falcon_setup, 'run_cmd', lambda cmd, timeout=10: (True, listing)):
            self.assertEqual(falcon_setup.nearby(), [FALCON_A, FALCON_B])


class RecordingLink:
    connected = True

    def __init__(self):
        self.sent = []

    def publish(self, topic, payload=b""):
        self.sent.append((topic, payload))


def amr(state, error=0, seconds=0):
    return bytes([state]) + error.to_bytes(2, "big") + seconds.to_bytes(4, "big")


class FalconRecordingTests(unittest.TestCase):
    """SD recording and gimbal centring on a Falcon connected directly."""

    def setUp(self):
        self.camera = falcon_bridge.FalconCamera("cam3", FALCON_A, "10.0.0.9", None, ("127.0.0.1", 8890, "publish:cam3", ""))
        self.link = self.camera._link = RecordingLink()
        self.camera.RECORD_ANSWER_S = 1

    def answer_later(self, *payloads):
        def run():
            for payload in payloads:
                time.sleep(0.05)
                self.camera._record_event(payload)
        threading.Thread(target=run, daemon=True).start()

    def test_start_asks_for_the_boundary_and_falls_back_without_one(self):
        self.answer_later(amr(2, falcon.NO_BOUNDARY), amr(0))
        self.assertEqual(self.camera.record("start"), (True, "SD recording started"))
        commands = [payload for topic, payload in self.link.sent if topic == "ALR"]
        self.assertEqual(commands, [bytes([0, 1, 0, 1]), bytes([0, 1, 0, 0])])
        self.assertEqual(self.camera.status()["record"]["state"], "recording")

    def test_refusal_is_told_and_stays_shown(self):
        self.answer_later(amr(2, 1001))
        self.assertEqual(self.camera.record("start"), (False, "The Falcon cannot record: no SD card in the Falcon"))
        # The regular state answer carries no error code: the refusal is kept.
        self.camera._record_state(bytes([2, 0, 0, 0, 0]))
        self.assertEqual(self.camera.status()["record"]["error"], 1001)

    def test_stop_pause_and_no_answer(self):
        self.answer_later(amr(2))
        self.assertEqual(self.camera.record("stop"), (True, "SD recording stopped"))
        self.assertEqual(self.link.sent[0], ("ALR", bytes([3, 1, 0, 0])))
        self.assertEqual(self.camera.record("pause"), (False, "The Falcon did not answer"))
        self.assertEqual(self.camera.record("erase")[0], False)

    def test_no_card_is_refused_before_asking(self):
        self.camera._set(sd={"present": False, "ready": False, "total_gb": 0, "free_gb": 0})
        self.assertEqual(self.camera.record("start"), (False, "There is no SD card in the Falcon"))
        self.assertEqual(self.link.sent, [])

    def test_recenter_not_while_recording(self):
        self.assertTrue(self.camera.recenter()[0])
        self.assertEqual([topic for topic, _ in self.link.sent], ["CVR", "CUR"])
        self.camera._record_event(amr(0))
        self.assertEqual(self.camera.recenter(), (False, "Stop the SD recording first"))

    def test_calibration_states(self):
        self.assertEqual(falcon.parse_calibration(b"\x02"), {"state": "ok", "raw": "02"})
        self.assertEqual(falcon.parse_calibration(b"\x07\x01")["state"], "unknown")
        self.assertIsNone(falcon.parse_calibration(b""))

    def test_not_connected(self):
        self.camera._link = None
        self.assertFalse(self.camera.record("start")[0])
        self.assertFalse(self.camera.recenter()[0])

