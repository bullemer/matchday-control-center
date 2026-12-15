"""The fast program: this computer's clock, no reference camera, cameras may drop out."""
import time
import unittest
from unittest.mock import patch

import fast_switcher
import media_engine
import play_state


class Picture:
    width, height = 1280, 720

    def __init__(self, name=""):
        self.name = name

    def reformat(self, **_):
        return self


class Monitor:
    reference = "cam1"


def switcher(**kw):
    return fast_switcher.FastSwitcher(Monitor(), "rtmp://unused", 1280, 720, **kw)


class ClockTests(unittest.TestCase):
    def test_frames_are_placed_by_arrival_and_jitter_is_smoothed(self):
        s = switcher()
        s.ingest("cam2", "a", 100.0, Picture(), arrived=500.30)
        s.ingest("cam2", "a", 100.04, Picture(), arrived=500.42)   # arrived 80 ms late
        s.ingest("cam2", "a", 100.08, Picture(), arrived=500.37)   # a faster packet: the true delay
        stamps = [round(item[0], 3) for item in s.video["cam2"]]
        self.assertEqual(stamps[0], 500.30)
        self.assertAlmostEqual(stamps[1], 500.34, places=2)        # not 500.42
        self.assertAlmostEqual(s.offsets["cam2"], 400.29, places=2)

    def test_a_new_connection_starts_a_new_clock(self):
        s = switcher()
        s.ingest("cam2", "a", 100.0, Picture(), arrived=500.0)
        s.ingest("cam2", "b", 3.0, Picture(), arrived=501.0)
        self.assertEqual(len(s.video["cam2"]), 1)
        self.assertAlmostEqual(s.video["cam2"][0][0], 501.0)

    def test_without_arrival_time_or_in_portrait_nothing_is_taken(self):
        s = switcher()
        s.ingest("cam2", "a", 1.0, Picture())
        tall = Picture()
        tall.width, tall.height = 720, 1280
        s.ingest("cam3", "a", 1.0, tall, arrived=5.0)
        self.assertEqual(s.video, {})

    def test_every_camera_with_a_recent_picture_is_ready(self):
        s = switcher(cameras=("cam1", "cam2", "cam3"))
        old, new = Picture("old"), Picture("new")
        s.ingest("cam1", "a", 0.0, old, arrived=10.00)
        s.ingest("cam1", "a", 0.04, new, arrived=10.04)
        s.ingest("cam2", "a", 7.0, Picture(), arrived=9.0)          # last picture a second ago
        choices = s._select(None, 10.05)
        self.assertIs(choices["cam1"], new)
        self.assertEqual(s.ready, {"cam1": True, "cam2": False, "cam3": False})
        self.assertIs(s._select(None, 10.01)["cam1"], old)          # never a picture from the future

    def test_sound_follows_the_chosen_camera(self):
        s = switcher()
        s.ingest("cam1", "a", 1.0, Picture(), arrived=11.0)
        s.sound(48000, b"\0" * 4096)
        self.assertEqual(s.audio[-1][0], 48000 + 10 * 48000)
        s.set_sound("cam2")
        self.assertEqual(len(s.audio), 0)
        s.sound(48000, b"\0" * 4096)                                # cam2 has no clock yet
        self.assertEqual(len(s.audio), 0)


class EngineTests(unittest.TestCase):
    def tearDown(self):
        media_engine._armed = None
        media_engine._fast = False

    def test_fast_auto_survives_a_replaced_relay_but_not_the_operator(self):
        media_engine._armed = dict(fast=True, engine=None, angles={"cam1": None, "cam2": None}, settings=None)
        media_engine.disarm(production=True)
        self.assertIsNotNone(media_engine._armed)
        media_engine.disarm()
        self.assertIsNone(media_engine._armed)
        media_engine._armed = dict(engine=object(), angles={}, settings=None)   # the aligned program
        media_engine.disarm(production=True)
        self.assertIsNone(media_engine._armed)

    def test_fast_auto_pauses_for_framing_and_analysis_restarts(self):
        import ai_director
        import app
        permit = dict(fast=True, engine=None, angles={"cam1": None, "cam2": None}, settings=media_engine._auto_signatures())
        policy = dict(zoom="operator", tracking="local", max_zoom=10)
        app.app.config.update(OPERATOR_PASSWORD="test", OPERATOR_USER="ops")
        client = app.app.test_client()
        def post(path, body):
            return client.post(f"/api/cameras/cam1/{path}", json=body, auth=("ops", "test")).status_code
        with patch.object(app, "get_cameras", return_value=[dict(id="cam1", shot_policy=policy)]), \
                patch.object(app, "phone_config", return_value=dict(mode="gimbal")), \
                patch.object(app.camera_control, "request_zoom", return_value=2), \
                patch.object(app.camera_control, "request_action"), \
                patch.dict(ai_director._settings, enabled=True, suggest=True), \
                patch.object(ai_director, "_state_age", return_value=1e9):
            status = media_engine.production_status
            fast = patch.object(media_engine, "production_status", side_effect=lambda: dict(status(), mode="fast"))
            fast.start()
            self.addCleanup(fast.stop)
            media_engine._armed = permit
            self.assertEqual(post("zoom", {"step": 1}), 200)
            self.assertEqual(post("action", {"action": "start_tracking"}), 202)
            ai_director._update_suggestion()             # the worker crashed: no fresh analysis
            self.assertIs(media_engine._armed, permit)
            media_engine._armed = dict(engine=object(), angles={}, settings=None)
            ai_director._suggester.current = None
            post("zoom", {"step": 1})                    # the aligned program needs its fixed framing
            self.assertIsNone(media_engine._armed)
            self.assertEqual(media_engine._disarm_reason, "Check framing after zoom")
            media_engine._armed = permit
            ai_director._settings["suggest"] = False
            ai_director._update_suggestion()
            self.assertIsNone(media_engine._armed)
            self.assertNotEqual(media_engine._disarm_reason, "Operator control")

    def test_arming_needs_the_fast_program_on_air(self):
        with patch.object(media_engine, "_aligned", None):
            with self.assertRaisesRegex(ValueError, "Switch fast cuts on"):
                media_engine.arm_fast()

    def test_aligned_buffer_is_refused_while_fast_cuts_are_on(self):
        media_engine._fast = True
        with self.assertRaisesRegex(ValueError, "Switch fast cuts off first"):
            media_engine.buffer_action("prepare")

    def test_auto_waits_without_a_fresh_picture_group(self):
        engine = switcher()
        permit = dict(fast=True, angles={"cam1": None, "cam2": None})
        with patch.object(media_engine, "_aligned", engine):
            self.assertEqual(media_engine._fast_angles(permit, None), set())
            stale = dict(session=engine.session, mono=time.monotonic() - 5, tokens={})
            self.assertEqual(media_engine._fast_angles(permit, stale), set())


class RankTests(unittest.TestCase):
    def test_moving_cameras_are_ranked_by_picture_score_alone(self):
        settings = {"cam1": {"shot_role": "tactical", "shot_policy": {"selection": "auto"}},
                    "cam2": {"shot_role": "left_goal", "shot_policy": {"selection": "auto"}}}
        state = {"play": {"kind": "measured", "xy": [0, 0]}, "cams": {}}
        scores, _ = play_state.rank({"cam1": 50, "cam2": 60}, state, settings, {}, automatic=True, plain=True)
        self.assertEqual(scores, {"cam1": 50, "cam2": 60})


if __name__ == "__main__":
    unittest.main()
