"""Sound and picture stay together: how cameras and feeds are read and published.

Measured with a camera that flashes and beeps at the same instant (true offset 27 ms): ffmpeg
reading a feed over RTSP reported 330 ms on the camera slot itself and another value after
every cut; the relay moved the picture's clock apart from the sound's; and the audio of an
RTSP publication reached the media server late by a different amount at every start.
"""
import unittest
from unittest.mock import patch

from test_control import m


class ReaderTests(unittest.TestCase):
    def test_reader_by_codec(self):
        with patch.object(m, '_ffmpeg_reads_srt', return_value=True):
            self.assertEqual(m._reader(['H264', 'MPEG-4 Audio']), 'rtmp')
            self.assertEqual(m._reader(['H264']), 'rtmp')                       # a camera without sound
            self.assertEqual(m._reader(['H265', 'MPEG-4 Audio']), 'srt')         # ffmpeg 6.1 finds no H.265 picture over RTMP
            self.assertEqual(m._reader(['H264', 'MPEG-4 Audio', 'KLV']), 'rtmp')  # data tracks do not matter
            for other in (['H264', 'Opus'], ['AV1', 'MPEG-4 Audio'], ['H264', 'MPEG-4 Audio', 'MPEG-4 Audio'], ['MPEG-4 Audio'], []):
                self.assertEqual(m._reader(other), 'rtsp', other)
        with patch.object(m, '_ffmpeg_reads_srt', return_value=False):
            self.assertEqual(m._reader(['H265', 'MPEG-4 Audio']), 'rtsp')         # ffmpeg without SRT: as before

    def test_camera_with_picture_is_read_with_one_clock(self):
        with patch.object(m, '_relay_uses_nvenc', return_value=False), patch.object(m, '_ffmpeg_reads_srt', return_value=True), \
                patch.object(m, '_camera_tracks', {'cam1': ['H264', 'MPEG-4 Audio'], 'cam2': ['H265', 'MPEG-4 Audio'], 'cam3': ['VP9', 'Opus']}):
            h264, h265, other, unknown = (m._camera_input(c) for c in ('cam1', 'cam2', 'cam3', 'cam4'))
        self.assertEqual(h264[-1], m.RTMP_BASE + '/cam1')
        self.assertEqual(h265[-1], f'srt://127.0.0.1:{m.SRT_PORT}?streamid=read:cam2&latency=20000')
        self.assertEqual(other[-1], m.RTSP_BASE + '/cam3')
        self.assertEqual(unknown[-1], m.RTSP_BASE + '/cam4')
        for cmd in (h264, h265, other, unknown):
            self.assertEqual(cmd[:2], ['-thread_queue_size', '512'])
            self.assertIn('-probesize', cmd)
        for cmd in (h264, h265):
            self.assertNotIn('-rtsp_transport', cmd)
            self.assertEqual(cmd[cmd.index('-rw_timeout') + 1], '5000000')

    def test_a_camera_that_only_gives_sound_stays_on_rtsp(self):
        # one track: nothing to keep together, and RTSP can leave the picture out
        with patch.object(m, '_camera_tracks', {'cam1': ['H264', 'MPEG-4 Audio']}):
            cmd = m._camera_input('cam1', audio_only=True)
        self.assertEqual(cmd[-1], m.RTSP_BASE + '/cam1')
        self.assertEqual(cmd[cmd.index('-allowed_media_types') + 1], 'audio')

    def test_paths_and_probe_remember_the_track_codecs(self):
        from unittest.mock import MagicMock
        response = MagicMock()
        response.json.return_value = {'items': [{'name': 'cam1', 'ready': True, 'tracks': ['H265', 'MPEG-4 Audio']},
                                                {'name': 'cam2', 'ready': False, 'tracks': []}]}
        with patch.object(m.requests, 'get', return_value=response), patch.object(m, '_camera_tracks', {'cam2': ['H264'], 'cam3': ['H264']}), \
                patch.object(m, '_camera_audio', {'cam3': True}), patch.object(m, '_camera_source', {}), patch.object(m, '_inputs', {}), \
                patch.object(m, '_input_bytes', {}), patch.object(m, '_srt_stats', {}):
            m._paths()
            self.assertEqual(m._camera_tracks, {'cam1': ['H265', 'MPEG-4 Audio']})
        response = MagicMock(status_code=200)
        response.json.return_value = {'ready': True, 'tracks': ['H264', 'MPEG-4 Audio']}
        with patch.object(m.requests, 'get', return_value=response), patch.object(m, '_camera_tracks', {}):
            m._probe('cam4')
            self.assertEqual(m._camera_tracks, {'cam4': ['H264', 'MPEG-4 Audio']})


class RelayTests(unittest.TestCase):
    def relay(self, cam='cam2', wanted=None, layout=None):
        layout = layout or {'mode': 'single', 'main': cam, 'secondary': 'cam5', 'position': 'top-right'}
        with patch.object(m, '_probe', return_value={'video', 'audio'}), patch.object(m, '_layout', layout), \
                patch.object(m, '_camera_tracks', {c: ['H264', 'MPEG-4 Audio'] for c in m.CAMERA_IDS}):
            cmd, channels, *_ = m._relay_command(cam, wanted if wanted is not None else {cam: 0.0})
        return cmd, cmd[cmd.index('-filter_complex') + 1], channels

    def test_picture_and_sound_of_the_camera_start_at_the_same_instant(self):
        cmd, graph, _ = self.relay()
        cut = f'trim=start={m.JOIN_TRIM},setpts=PTS-{m.JOIN_TRIM}/TB,'
        self.assertIn(f'[0:v:0]{cut}scale=', graph)
        self.assertIn(f'[0:a:0]a{cut.replace(",setpts", ",asetpts")}aresample=48000:async=1', graph)
        self.assertNotIn('STARTPTS', graph)               # the picture's clock is not moved on its own
        # a later key frame: the first picture is held; it starts with the sound's first packet
        self.assertIn(f'fps=30:start_time={m.PICTURE_START}[live]', graph)
        self.assertEqual(m.PICTURE_START, '-0.0213')

    def test_sound_from_another_camera_or_a_microphone_is_not_cut(self):
        with patch.object(m, '_usb_device_available', return_value=True), patch.object(m, '_channel_available', return_value=True):
            cmd, graph, channels = self.relay('cam2', {'cam1': 0.0, 'usb:mic': 0.0})
        self.assertEqual(graph.count('atrim='), 0)        # cam1 gives only sound here, the mic has its own delay setting
        self.assertEqual(graph.count('trim=start='), 1)   # the picture of cam2

    def test_second_picture_and_its_sound_are_cut_alike(self):
        layout = {'mode': 'pip', 'main': 'cam1', 'secondary': 'cam5', 'position': 'top-right'}
        cmd, graph, _ = self.relay('cam1', {'cam1': 0.0, 'cam5': 0.0}, layout)
        self.assertEqual(graph.count('[0:v:0]trim=start='), 1)
        self.assertEqual(graph.count('[1:v:0]trim=start='), 1)
        self.assertEqual(graph.count('[0:a:0]atrim=start='), 1)
        self.assertEqual(graph.count('[1:a:0]atrim=start='), 1)

    def test_program_is_published_over_rtsp_without_audio_bundling(self):
        cmd, _, _ = self.relay()
        i = cmd.index(m.RTSP_BASE + '/program')
        # RTSP: the media server hands over at once (RTMP: two seconds of analysis, then a burst).
        # muxdelay 0: one AAC frame per packet, or the sound's first packet arrives late.
        self.assertEqual(cmd[i - 6:i], ['-muxdelay', '0', '-f', 'rtsp', '-rtsp_transport', 'tcp'])


class OutputTests(unittest.TestCase):
    def test_encoder_publishes_without_audio_bundling(self):
        with patch.object(m, 'Process') as proc, patch.object(m, 'ensure_frame'), patch.object(m, '_encoder_proc', None), \
                patch.object(m, 'OverlayFeeder'), patch.object(m, '_overlay_feeder', None):
            m._launch_encoder()
        enc = proc.call_args.args[0]
        self.assertEqual(enc[-6:], ['-muxdelay', '0', '-f', 'rtsp', '-rtsp_transport', 'tcp', m.RTSP_BASE + '/final'][-6:])
        self.assertEqual(enc[-7:-5], ['-muxdelay', '0'])
        vf = enc[enc.index('-filter_complex') + 1]
        self.assertRegex(vf, r'^\[0:v\]scale=\d+:\d+,fps=30:start_time=-0\.0213\[base\];')

    def test_recorder_and_platforms_read_the_finished_picture_over_rtmp(self):
        self.assertEqual(m._final_input()[-2:], ['-i', m.RTMP_BASE + '/final'])
        target = m.make_target('custom', '', 'rtmp://example.invalid/live')
        with patch.object(m, 'Process') as proc:
            m._launch_pusher(target)
        cmd = proc.call_args.args[0]
        self.assertEqual(cmd[cmd.index('-i') + 1], m.RTMP_BASE + '/final')
        self.assertNotIn('-rtsp_transport', cmd)
        self.assertEqual(cmd[-1], 'rtmp://example.invalid/live')


if __name__ == '__main__':
    unittest.main()
