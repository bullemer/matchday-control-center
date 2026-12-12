import struct
import unittest

import falcon


def rtp(ssrc, ts, payload, pt=96):
    return bytes((0x80, pt, 0, 0)) + struct.pack(">II", ts, ssrc) + payload


SC = b"\0\0\0\1"


class Collected:
    def __init__(self):
        self.video, self.audio = [], []
        self.depay = falcon.Depay(lambda *a: self.video.append(a), lambda *a: self.audio.append(a))


class IdentityTests(unittest.TestCase):
    def test_id_comes_from_the_cpu_serial(self):
        # firmware: last six hex digits of sha256(serial)
        self.assertEqual(falcon.falcon_id("0123456789abcdef"), "Xbt-F-76929f")
        self.assertEqual(falcon.falcon_id("0123456789abcdef\n"), falcon.falcon_id("0123456789abcdef"))
        self.assertTrue(falcon.is_falcon_id("Xbt-F-1a2b3c"))
        self.assertFalse(falcon.is_falcon_id("Xbt-F-1a2b3"))

    def test_version_answer_carries_the_serial(self):
        aza = bytes((6, 2, 1, 10)) + b"0123456789abcdef" + b"SERIAL0001" + b"\0" * 20
        info = falcon.parse_version(aza)
        self.assertEqual(info["firmware"], "6.2.1")
        self.assertEqual(info["cpu_serial"], "0123456789abcdef")
        self.assertEqual(info["device_serial"], "SERIAL0001")
        self.assertEqual(info["id"], falcon.falcon_id("0123456789abcdef"))
        self.assertIsNone(falcon.parse_version(b"\x06"))
        self.assertEqual(falcon.parse_version(bytes((6, 2, 1, 10)) + b"not-a-serial\0")["id"], "")

    def test_hotspot_password(self):
        # reference: echo -n "<name>DragonflySalt" | sha256sum | cut -c1-11 (firmware script)
        self.assertEqual(falcon.hotspot_password("Xbt-F-1a2b3c"), "d3e1ed008f7")
        self.assertEqual(falcon.hotspot_password("Xbt-F-000000"), "cd20d767bbe")

    def test_wifi_password_is_base64(self):
        self.assertEqual(falcon.wifi_config("Pitch Wi-Fi", "s3cret pw"),
                         b'{"ssid": "Pitch Wi-Fi", "password": "czNjcmV0IHB3"}')
        self.assertEqual(falcon.wifi_result('{"success":true,"wifi_added":{"id":"1","ssid":"x"}}')[0], True)
        self.assertEqual(falcon.wifi_result('{"error_code":"UC01"}'), (False, "wrong Wi-Fi password"))
        self.assertTrue(falcon.wifi_result('{"error_code":"UC02"}')[0])  # joined, no internet: fine for us
        self.assertFalse(falcon.wifi_result("garbage")[0])


class StatusTests(unittest.TestCase):
    def test_modes(self):
        modes = falcon.parse_modes(bytes.fromhex("000b" "000100" "000b00" "002400"))
        self.assertEqual(modes, {"current": 11, "supported": [1, 11, 36]})
        self.assertEqual(falcon.mode_label(11), "Football 11v11")
        self.assertEqual(falcon.mode_label(0), "none selected")
        self.assertEqual(falcon.mode_label(999), "Mode 999")
        self.assertEqual(falcon.set_mode_payload(11), b"\x00\x0b")

    def test_battery_record_sd(self):
        self.assertEqual(falcon.parse_battery(b"\x38\x01"), {"percent": 56, "charging": True})
        self.assertIsNone(falcon.parse_battery(b""))
        # AMR: state, u16 error, u32 seconds
        self.assertEqual(falcon.parse_record_event(b"\x02\x03\xe9"), {"state": "idle", "error": 1001, "seconds": 0})
        self.assertEqual(falcon.parse_record_event(bytes.fromhex("00" "0000" "0000003c" "0000")),
                         {"state": "recording", "error": 0, "seconds": 60})
        self.assertEqual(falcon.parse_record_event(b"\x03")["state"], "countdown")
        # AKA: state, u32 seconds, ai, boundary, origin, u16 countdown, u16 marks; no error code
        aka = bytes.fromhex("00" "000003e9" "00" "00" "00" "0000" "0002")
        self.assertEqual(falcon.parse_record_state(aka), {"state": "recording", "error": 0, "seconds": 1001})
        self.assertIsNone(falcon.parse_record_state(b""))
        # CSA: mount state, total and free in tenths of a GB (little-endian)
        self.assertEqual(falcon.parse_sd(bytes.fromhex("01" "50020000" "1e010000")),
                         {"present": True, "ready": True, "total_gb": 59.2, "free_gb": 28.6})
        self.assertEqual(falcon.parse_sd(bytes(9)), {"present": False, "ready": False, "total_gb": 0.0, "free_gb": 0.0})
        self.assertEqual(falcon.parse_sd(bytes.fromhex("02" "50020000" "00000000"))["ready"], False)
        self.assertFalse(falcon.parse_sd(bytes(8))["present"])
        self.assertTrue(falcon.parse_sd(b"\0\1")["present"])
        self.assertIsNone(falcon.parse_sd(b""))

    def test_stream_request_matches_the_xbotgo_app(self):
        # _startPushStream as sent by the XbotGo app 5.4.0 to firmware 6.2.1
        captured = bytes.fromhex("08d20910d30918d409220c3139322e3136382e352e39382a0f086410800a18d005201e28c08db701"
                                 "2a0e086410800a18d005201e2880897a2a0e086410800a18d005201e28d5b0512a0e086410800518e802201e28b8a036"
                                 "30d8dc03")
        app_ladder = [(1280, 720, 30, 3_000_000), (1280, 720, 30, 2_000_000), (1280, 720, 30, 1_333_333),
                      (640, 360, 30, 888_888)]
        self.assertEqual(falcon.pull_stream_params(["192.168.5.98"], 61016, app_ladder), captured)

    def test_a_quality_never_changes_resolution_by_itself(self):
        # A step to another resolution takes the slot off air for a moment (see falcon.Output).
        for key, ladder in falcon.QUALITIES.items():
            self.assertEqual(len({(w, h) for w, h, _, _ in ladder}), 1, key)
            rates = [bps for _, _, _, bps in ladder]
            self.assertEqual(rates, sorted(rates, reverse=True), key)


class DepayTests(unittest.TestCase):
    def test_video_frame_from_raw_and_prefixed_packets(self):
        c = Collected()
        sps, pps = bytes((0x67, 0x64, 0, 0x28)), bytes((0x68, 0xEE, 0x31))
        c.depay.push(rtp(1234, 0, SC + sps))
        c.depay.push(rtp(1234, 0, SC + pps))
        c.depay.push(rtp(1234, 0, bytes((0x9C, 0x65)) + SC + bytes((0x65, 0xB8, 0, 4))))
        c.depay.push(rtp(1234, 0, bytes((0x1C, 0x65)) + bytes((0x11, 0x22))))
        c.depay.push(rtp(1234, 33, bytes((0x9C, 0x41)) + SC + bytes((0x41, 0x9A, 1))))  # closes frame 0
        c.depay.flush()
        self.assertEqual(len(c.video), 2)
        nals, key, pts, got_sps, got_pps = c.video[0]
        self.assertEqual((nals, key, pts), ([bytes((0x65, 0xB8, 0, 4, 0x11, 0x22))], True, 0))
        self.assertEqual((got_sps, got_pps), (sps, pps))
        self.assertEqual((c.video[1][1], c.video[1][2]), (False, 33_000))

    def test_a_frame_cut_off_by_a_stop_is_dropped(self):
        c = Collected()
        c.depay.push(rtp(1234, 0, SC + bytes((0x65, 1, 2))))
        c.depay.push(rtp(1234, 33, SC + bytes((0x41, 3))))   # closes frame 0; frame 33 is open
        c.depay.reset()
        c.depay.flush()
        self.assertEqual([v[2] for v in c.video], [0])

    def test_two_audio_frames_per_packet(self):
        # header{payloadLength, timestamp µs}; firmware 6.2.1 packs two per RTP packet
        c = Collected()
        h1, h2 = bytes((0x08, 0x03, 0x10, 0xFE, 0xA5, 0x01)), bytes((0x08, 0x02, 0x10, 0xD4, 0xCC, 0x02))
        c.depay.push(rtp(1235, 42, bytes((len(h1),)) + h1 + b"\x21\x1b\x4f" + bytes((len(h2),)) + h2 + b"\x21\x2b", pt=98))
        self.assertEqual([(a, t) for a, t, _, _ in c.audio], [(b"\x21\x1b\x4f", 21246), (b"\x21\x2b", 42580)])
        self.assertEqual(c.audio[0][2:], (48000, 2))

    def test_codec_config_sets_rate_and_channels_and_empty_records_are_skipped(self):
        c = Collected()
        cfg = bytes((0x10,)) + b"\xc4\xd8\x02" + bytes((0x18, 0x01))          # 44100 Hz, 1 channel
        head = bytes((0x08, 0x02, 0x1A, len(cfg))) + cfg
        empty = bytes((0x08, 0x00))
        c.depay.push(rtp(1235, 5, bytes((len(head),)) + head + b"\xaa\xbb", pt=98))
        self.assertEqual(c.audio, [(b"\xaa\xbb", 5000, 44100, 1)])
        c.depay.push(rtp(1235, 6, bytes((len(empty),)) + empty, pt=98))  # length 0 = "the rest": nothing left
        self.assertEqual(len(c.audio), 1)

    def test_garbage_is_ignored(self):
        c = Collected()
        for junk in (b"", b"\x80", b"\x00" * 20, rtp(1235, 1, b"\xff\xff\xff\xff\xff"), rtp(9, 1, b"abc")):
            c.depay.push(junk)
        c.depay.flush()
        self.assertEqual((c.video, c.audio), ([], []))

    def test_split_annexb(self):
        self.assertEqual(falcon.split_annexb(b"\0\0\0\1\x67\1\0\0\1\x68\2\0\0\0\1\x65\3"),
                         [b"\x67\1", b"\x68\2", b"\x65\3"])


class TimelineTests(unittest.TestCase):
    def test_restart_of_the_falcon_clock_continues_the_timeline(self):
        t = falcon.Timeline()
        self.assertEqual([t.map(0), t.map(33_000), t.map(21_000)], [0, 33_000, 21_000])
        t.map(10_000_000)  # more than 5 s ahead: also a restart
        self.assertEqual(t.restarts, 1)
        before = t.map(10_033_000)
        a, b = t.map(0), t.map(33_000)  # the Falcon started the push stream again
        self.assertGreater(a, before)
        self.assertEqual(b - a, 33_000)
        self.assertEqual(t.restarts, 2)


class TsMuxerTests(unittest.TestCase):
    def setUp(self):
        self.out = bytearray()
        self.mux = falcon.TsMuxer(self.out.extend)

    def packets(self):
        self.assertEqual(len(self.out) % 188, 0)
        return [bytes(self.out[i:i + 188]) for i in range(0, len(self.out), 188)]

    def test_nothing_before_the_first_key_frame(self):
        self.mux.audio(b"\x21\x1b", 0, 48000, 2)
        self.mux.video([b"\x41\x9a"], False, 0, b"\x67\x64", b"\x68\xee")
        self.assertEqual(self.out, b"")

    def test_tables_packets_and_continuity(self):
        sps, pps = b"\x67\x64\x00\x28", b"\x68\xee\x31"
        self.mux.video([b"\x65" + bytes(range(256)) * 3], True, 0, sps, pps)   # several packets
        self.mux.audio(b"\x21\x1b\x4f", 21_000, 48000, 2)
        self.mux.video([b"\x41\x9a\x01"], False, 33_000, sps, pps)
        packets = self.packets()
        self.assertTrue(all(p[0] == 0x47 for p in packets))
        pid = lambda p: ((p[1] & 0x1F) << 8) | p[2]
        self.assertEqual([pid(p) for p in packets[:2]], [0, falcon.TsMuxer.PMT_PID])
        for table in packets[:2]:  # a section's CRC over itself is 0
            section = table[5:5 + 3 + (((table[6] & 0x0F) << 8) | table[7])]
            self.assertEqual(falcon._crc32_mpeg(section), 0)
        for want in (falcon.TsMuxer.VIDEO_PID, falcon.TsMuxer.AUDIO_PID):
            counters = [p[3] & 0x0F for p in packets if pid(p) == want]
            self.assertEqual(counters, [i & 0x0F for i in range(len(counters))])
        video = b"".join(self.payload(p) for p in packets if pid(p) == falcon.TsMuxer.VIDEO_PID)
        self.assertIn(falcon._AUD + SC + sps + SC + pps + SC + b"\x65", video)   # parameter sets in the stream
        audio = [p for p in packets if pid(p) == falcon.TsMuxer.AUDIO_PID]
        self.assertEqual(len(audio), 1)
        self.assertIn(falcon.adts_header(3) + b"\x21\x1b\x4f", self.payload(audio[0]))

    @staticmethod
    def payload(packet):
        control = (packet[3] >> 4) & 3
        start = 4 + (1 + packet[4] if control & 2 else 0)
        return packet[start:] if control & 1 else b""

    def test_adts_header(self):
        head = falcon.adts_header(3)
        self.assertEqual(head[:2], b"\xff\xf1")
        self.assertEqual(((head[3] & 3) << 11) | (head[4] << 3) | (head[5] >> 5), 10)   # frame length incl. header
        self.assertEqual((head[2] >> 2) & 0x0F, 3)                                      # 48 kHz


if __name__ == "__main__":
    unittest.main()


class FakeWriter:
    def __init__(self):
        self.data, self.closed, self.dropped, self.up = bytearray(), False, 0, True

    def write(self, data):
        self.data += data

    def alive(self):
        return self.up and not self.closed

    def close(self):
        self.closed = True


class OutputTests(unittest.TestCase):
    SPS_1080, SPS_720, PPS = bytes((0x67, 0x64, 0, 0x28)), bytes((0x67, 0x64, 0, 0x1F)), bytes((0x68, 0xEE))

    def setUp(self):
        self.writers = []
        self.out = falcon.Output(lambda: self.writers.append(FakeWriter()) or self.writers[-1])

    def key(self, pts, sps):
        self.out.video([bytes((0x65, 1))], True, pts, sps, self.PPS)

    def test_nothing_is_published_before_the_first_key_frame(self):
        self.out.video([bytes((0x41, 1))], False, 0, None, None)
        self.out.audio(b"\x21", 0, 48000, 2)
        self.assertEqual(self.writers, [])
        self.assertTrue(self.out.alive())
        self.key(33_000, self.SPS_1080)
        self.assertEqual(len(self.writers), 1)
        self.assertTrue(self.writers[0].data)

    def test_same_format_keeps_the_publication(self):
        self.key(0, self.SPS_1080)
        self.out.video([bytes((0x41, 1))], False, 33_000, self.SPS_1080, self.PPS)
        self.key(1_000_000, self.SPS_1080)   # e.g. the stream was asked for again after a stall
        self.assertEqual((len(self.writers), self.out.publications), (1, 1))
        self.assertFalse(self.writers[0].closed)

    def test_another_resolution_starts_a_new_publication(self):
        self.key(0, self.SPS_1080)
        self.out.video([bytes((0x41, 1))], False, 33_000, self.SPS_1080, self.PPS)
        before = len(self.writers[0].data)
        self.key(66_000, self.SPS_720)
        self.assertEqual(len(self.writers), 2)
        self.assertTrue(self.writers[0].closed)
        self.assertEqual(len(self.writers[0].data), before)     # nothing of the new format in the old one
        self.assertEqual(self.writers[1].data[0], 0x47)
        self.assertIn(self.SPS_720, bytes(self.writers[1].data))

    def test_close_takes_the_slot_offline_until_the_next_key_frame(self):
        self.key(0, self.SPS_1080)
        self.writers[0].dropped = 3
        self.out.close()
        self.assertTrue(self.writers[0].closed)
        self.out.video([bytes((0x41, 1))], False, 33_000, self.SPS_1080, self.PPS)
        self.out.audio(b"\x21", 40_000, 48000, 2)
        self.assertEqual(len(self.writers), 1)                   # waits for a key frame
        self.key(66_000, self.SPS_1080)
        self.assertEqual(len(self.writers), 2)
        self.writers[1].dropped = 2
        self.assertEqual(self.out.dropped_now(), 5)

    def test_after_a_restart_pictures_wait_for_the_key_frame(self):
        self.key(0, self.SPS_1080)
        size = len(self.writers[0].data)
        self.out.resync()
        self.out.video([bytes((0x41, 1))], False, 33_000, self.SPS_1080, self.PPS)
        self.assertEqual(len(self.writers[0].data), size)
        self.key(66_000, self.SPS_1080)
        self.out.video([bytes((0x41, 1))], False, 99_000, self.SPS_1080, self.PPS)
        self.assertGreater(len(self.writers[0].data), size)
        self.assertEqual(len(self.writers), 1)

    def test_reports_an_input_the_media_server_closed(self):
        self.key(0, self.SPS_1080)
        self.writers[0].up = False
        self.assertFalse(self.out.alive())
