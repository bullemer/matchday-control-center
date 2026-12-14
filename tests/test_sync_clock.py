import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import av
import app
from camera_sync import Monitor
from frame_timeline import Frame, Timeline, frames
from scripts.benchmark_sync import recorded, synthetic
from sync_clock import Board, Event, PATTERN_MS, fit, paired


def run_events(origin=0, lag=0, offset=0):
    t = origin
    events = []
    for delay in (0, *PATTERN_MS):
        t += delay / 1000
        events.append(Event(t + offset, t + lag))
    return events


class SyncTests(unittest.TestCase):
    def test_signed_correction_and_drift_over_ten_minutes(self):
        for ppm in (-50, 50):
            row = synthetic(400, ppm)
            self.assertEqual(row['drift_ppm'], ppm)
            self.assertEqual(row['initial_correction_ms'], 400)
            self.assertEqual(row['lag_ms'], 160)
            self.assertEqual(row['checked'], 12)
            self.assertLess(row['p95_ms'], 1)

    def test_arrival_lag_is_independent_of_pts_and_validation(self):
        events = run_events(lag=.175, offset=-.4)
        batches = paired([events], [run_events()])
        info = fit(batches, 11)
        self.assertEqual((info['state'], info['correction_ms'], info['lag_ms']), ('measured', 400, 175))
        self.assertIsNone(info['drift_ppm'])
        self.assertEqual(fit(batches, 1000)['state'], 'expired')
        batches[0][3] = (Event(events[3].pts + .07, events[3].received), run_events()[3])
        info = fit(batches, 11)
        self.assertEqual((info['state'], info['p95_ms'], info['correction_ms']), ('degraded', 70, 400))
        self.assertFalse(paired([events], [run_events(60)]))

    def test_half_second_clock_jump_relearns(self):
        data = paired([run_events(), run_events(100, offset=.5)], [run_events(), run_events(100)])
        result = fit(data, 112)
        self.assertEqual((result['events'], result['correction_ms'], result['drift_ppm']), (8, -500, None))

    def test_regular_blinks_and_lost_edges_do_not_match(self):
        board = Board()
        for i in range(20):
            self.assertIsNone(board.push(Event(i, i), 255 * (i % 2)))
        board = Board()
        board.push(Event(-1, -1), 0)
        for i, event in enumerate(run_events()):
            if i != 4:
                self.assertIsNone(board.push(event, 0 if i % 2 else 255))

    def test_discontinuity_discards_old_events(self):
        for end in (0, 150, 3000):
            t = Timeline()
            t.push(Frame(150, Fraction(1, 1000), 0, 1, 100))
            t.runs.append(run_events())
            t.push(Frame(end, Fraction(1, 1000), 2, 3, 100))
            self.assertEqual(t.resets, 1)
            self.assertFalse(t.runs)

    def test_reference_generation_invalidates_all_comparisons(self):
        generations = {'cam1': 1, 'cam2': 1}
        m = Monitor('', generations.copy)
        m.reference = 'cam1'
        for cam in generations:
            t = Timeline()
            t.push(Frame(100, Fraction(1, 30), 0, time.monotonic_ns(), 0))
            t.runs.append(run_events(time.monotonic()-11))
            m.feeds[cam] = (1, t)
        self.assertEqual(m.status()['cameras']['cam2']['state'], 'measured')
        generations['cam1'] = 2
        status = m.status()
        self.assertEqual(status['cameras']['cam2']['state'], 'waiting for reference')
        self.assertFalse(status['pairs'])
        m.stop()
        self.assertFalse(m.status()['running'])

    def test_real_decode_known_frame_numbers_and_offset(self):
        with tempfile.TemporaryDirectory() as folder:
            files = [Path(folder) / name for name in ('a.mkv', 'b.mkv')]
            for path, delay in zip(files, (12, 0)):
                events = {round(e.pts*30)+delay+15 for e in run_events()}
                with av.open(str(path), 'w') as container:
                    stream = container.add_stream('ffv1', rate=30)
                    stream.width, stream.height, stream.pix_fmt = 64, 48, 'gray'
                    level = 10
                    for i in range(350):
                        if i in events:
                            level = 255 - level
                        frame = av.VideoFrame(64, 48, 'gray')
                        frame.pts = i
                        frame.time_base = Fraction(1, 30)
                        plane = frame.planes[0]
                        plane.update(bytes([level]) * plane.buffer_size)
                        for packet in stream.encode(frame):
                            container.mux(packet)
                    for packet in stream.encode():
                        container.mux(packet)
            decoded = list(frames(files[0]))
            self.assertEqual(len(decoded), 350)
            for i, frame in enumerate(decoded):
                self.assertLess(abs(float(frame.pts * frame.time_base) - i/30), .001)
            row = recorded(files)[0]
            self.assertEqual(row['correction_ms'], 400)
            self.assertNotIn('lag_ms', row)

    def test_api_operator_only_and_fixed_slot_allowlist(self):
        client = app.app.test_client()
        path = '/api/camera-sync'
        auth = ('operator', 'test')
        with patch.dict(app.app.config, OPERATOR_USER='operator', OPERATOR_PASSWORD='test'), \
                patch.object(app.media_engine, 'sync_monitor', Monitor('', lambda: {})) as monitor:
            try:
                request = dict(action='start', cameras=['cam1','cam2'], reference='cam1')
                self.assertEqual(client.post(path, json=request).status_code, 401)
                for bad in (['cam1'], ['cam1','cam1'], ['cam1','cam5'], ['cam2','cam3'], ['cam1','rtsp://x']):
                    self.assertEqual(client.post(path, auth=auth, json=dict(request, cameras=bad)).status_code, 400)
                self.assertTrue(client.post(path, auth=auth, json=request).json['sync']['running'])
                self.assertEqual(client.post(path, auth=auth, json=request).status_code, 400)
                self.assertFalse(client.post(path, auth=auth, json={'action':'stop'}).json['sync']['running'])
            finally:
                monitor.stop(wait=True)


class MonitorIdleTests(unittest.TestCase):
    def test_unused_measurement_stops_by_itself(self):
        import threading
        import camera_sync
        monitor = camera_sync.Monitor("rtsp://127.0.0.1:1", dict)
        self.assertFalse(monitor.expire(0))                       # nothing running
        monitor.reference, monitor.used = "cam1", 1000.0
        self.assertFalse(monitor.expire(1000.0 + camera_sync.IDLE_S - 1))
        # A running synchronised program counts as use.
        monitor.switcher = type("Engine", (), {"done": threading.Event()})()
        late = 1000.0 + camera_sync.IDLE_S + 5
        self.assertFalse(monitor.expire(late))
        monitor.switcher.done.set()
        self.assertFalse(monitor.expire(late + 1))
        self.assertTrue(monitor.expire(late + camera_sync.IDLE_S + 1))
        status = monitor.status()
        self.assertFalse(status["running"])
        self.assertIn("without use", status["note"])


if __name__ == "__main__":
    unittest.main()
