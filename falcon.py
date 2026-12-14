"""XbotGo Falcon: the wire protocol as far as the dashboard needs it. Pure code, no I/O.

Verified against Falcon firmware 6.2.1 (and the Matchday Camera Android app, which speaks the same).

Control and signalling run over the Falcon's own MQTT broker (port 1883, no login):
  AZR 01 -> AZA   firmware version and serial numbers (see parse_version)
  BPR 03 -> BPA   sport modes; AVR <u16 mode> -> AVA 01 sets one
  CTR 01 -> AJR   battery (AJR also arrives unasked); AKR 01 -> AKA record state (AMR = record events); CSR 01 -> CSA SD card
  ULWCR {json} -> ULWCA   join a Wi-Fi network (password Base64-encoded)
Live picture, with the Falcon id (its hotspot name, e.g. Xbt-F-1a2b3c) and a controller id we choose:
  capture/<falcon>/<controller>/_connect          08 01   -> monitor/<controller>/<falcon>/_connack
  capture/<falcon>/<controller>/_startPushStream  PullStreamParams (pull_stream_params)
  capture/<falcon>/<controller>/_keepPushStream   empty, every 2 s
  capture/<falcon>/<controller>/_stopPushStream   empty
The Falcon then connects as SRT caller to our listener and sends one RTP packet per SRT
message: H.264 with a small non-standard prefix, AAC with several frames per packet (Depay).
"""
import base64
import hashlib
import json
import re
import struct

MQTT_PORT = 1883
HOTSPOT_HOST = "192.168.5.1"
VIDEO_SSRC, AUDIO_SSRC, DATA_SSRC = 1234, 1235, 1236
FORMAT_H264 = 100
CONNECT_PAYLOAD = b"\x08\x01"

# Quality choices: each is a ladder (width, height, fps, bit/s). The Falcon uses the first
# level and may step down the list when the link to us is weak. One resolution per ladder:
# a step to another resolution is a new picture format, which takes the slot off air for a
# moment (see Output); a step in bit rate alone is not seen by anyone.
QUALITIES = {
    "1080p-8": [(1920, 1080, 30, 8_000_000), (1920, 1080, 30, 6_000_000), (1920, 1080, 30, 4_000_000), (1920, 1080, 30, 3_000_000)],
    "1080p-6": [(1920, 1080, 30, 6_000_000), (1920, 1080, 30, 4_000_000), (1920, 1080, 30, 3_000_000)],
    "1080p-4": [(1920, 1080, 30, 4_000_000), (1920, 1080, 30, 3_000_000), (1920, 1080, 30, 2_000_000)],
    "720p-4": [(1280, 720, 30, 4_000_000), (1280, 720, 30, 3_000_000), (1280, 720, 30, 2_000_000)],
    "720p-3": [(1280, 720, 30, 3_000_000), (1280, 720, 30, 2_000_000), (1280, 720, 30, 1_333_333)],
    "720p-2": [(1280, 720, 30, 2_000_000), (1280, 720, 30, 1_333_333), (1280, 720, 30, 1_000_000)],
    "360p-1": [(640, 360, 30, 1_000_000), (640, 360, 30, 700_000)],
}
DEFAULT_QUALITY = "1080p-6"


def quality_label(key):
    w, h, fps, bps = QUALITIES[key][0]
    return f"{h}p · {bps / 1e6:g} Mbit/s"


# Sport modes (ids from the XbotGo app; the Falcon reports which ones its firmware has).
MODE_LABELS = {
    11: "Football 11v11", 12: "Football 11v11 (U14)", 3: "Football 7v7", 4: "Football 7v7 (U14)",
    1: "Football 5v5", 2: "Football 5v5 (U14)", 13: "Football court / futsal", 14: "Football court / futsal (U14)",
    5: "Basketball full court", 6: "Basketball full court (U14)", 7: "Basketball half court",
    8: "Basketball half court (U14)", 17: "Ice hockey", 18: "Ice hockey (U14)",
    25: "Handball full court", 26: "Handball full court (U14)", 27: "Handball half court",
    28: "Handball half court (U14)", 40: "Volleyball", 15: "Lacrosse", 16: "Lacrosse (U14)",
    45: "American football (close)", 46: "American football (mid)", 47: "American football (far)",
    48: "Rugby", 49: "Flag football", 50: "Baseball", 23: "Tennis doubles", 24: "Tennis singles",
    31: "Pickleball doubles", 32: "Pickleball singles", 33: "Badminton doubles", 34: "Badminton singles",
    20: "Single person (follow me)",
    36: "Basketball full court, high angle", 37: "Basketball full court, high angle (U14)",
    38: "Basketball half court, high angle", 39: "Basketball half court, high angle (U14)",
    41: "Basketball half court, player tracking (low)", 42: "Basketball full court, player tracking (low)",
    43: "Basketball half court, player tracking (high)", 44: "Basketball full court, player tracking (high)",
}


def mode_label(mode):
    """0 is what the Falcon reports after power-on, before a mode was set."""
    return "none selected" if mode == 0 else MODE_LABELS.get(mode, f"Mode {mode}")


# ---------------------------------------------------------------- ids and passwords
def is_falcon_id(text):
    return bool(re.fullmatch(r"Xbt-F-[0-9a-fA-F]{6}", text or ""))


def falcon_id(cpu_serial):
    """The Falcon's id (= its hotspot name) from its CPU serial: the firmware takes the last
    six hex digits of SHA-256(serial). So a Falcon found on the network identifies itself."""
    return "Xbt-F-" + hashlib.sha256(cpu_serial.strip().encode()).hexdigest()[-6:]


def hotspot_password(fid):
    """Password of the Falcon's own hotspot: first 11 hex digits of SHA-256(name + salt).
    The firmware sets it on every start; it cannot be changed."""
    return hashlib.sha256((fid.strip() + "DragonflySalt").encode()).hexdigest()[:11]


def parse_version(aza):
    """AZA: four version bytes (a.b.c, hardware), then the CPU serial (16 characters) and the
    device serial, NUL-padded. Returns None for anything else."""
    if len(aza) < 4:
        return None
    text = aza[4:].split(b"\0", 1)[0].decode("ascii", "replace")
    serial = text[:16] if re.fullmatch(r"[0-9a-fA-F]{16}", text[:16]) else ""
    return {"firmware": f"{aza[0]}.{aza[1]}.{aza[2]}", "hardware": aza[3],
            "cpu_serial": serial, "device_serial": text[16:] if serial else text,
            "id": falcon_id(serial) if serial else ""}


def wifi_config(ssid, password):
    """ULWCR payload. The Falcon Base64-decodes the password before handing it to
    wpa_supplicant; a plain one ends up as junk (answer UC01, wrong key)."""
    return json.dumps({"ssid": ssid, "password": base64.b64encode(password.encode()).decode()}).encode()


WIFI_ERRORS = {"UC01": "wrong Wi-Fi password", "UC02": "joined, but that Wi-Fi has no internet",
               "UC12": "the Falcon was not ready, try again"}


def wifi_result(answer):
    """(ok, text) for a ULWCA answer."""
    try:
        data = json.loads(answer)
    except (ValueError, TypeError):
        return False, "The Falcon gave no usable answer"
    if data.get("success"):
        return True, "The Falcon joined the Wi-Fi"
    code = str(data.get("error_code") or "")
    if code == "UC02":  # joined; streaming on the local network does not need internet
        return True, "The Falcon joined the Wi-Fi (it has no internet there, which is fine)"
    return False, WIFI_ERRORS.get(code, f"The Falcon could not join (code {code or 'unknown'})")


# ---------------------------------------------------------------- status messages
def parse_modes(bpa):
    """BPA: u16 current mode, then 3-byte entries (u16 mode id, u8 flag)."""
    if len(bpa) < 2:
        return None
    ids = [struct.unpack_from(">H", bpa, i)[0] for i in range(2, len(bpa) - 2, 3)]
    return {"current": struct.unpack_from(">H", bpa, 0)[0], "supported": ids}


def set_mode_payload(mode):
    return struct.pack(">H", mode)


def parse_battery(ajr):
    return {"percent": ajr[0], "charging": len(ajr) > 1 and ajr[1] != 0} if ajr else None


RECORD_STATES = {0: "recording", 1: "paused", 2: "idle", 3: "countdown"}
NO_SD_CARD = 1001


def parse_record_state(aka):
    """AKA, the answer to AKR: u8 state, u32 seconds recorded, then flags. It carries no error code."""
    if not aka:
        return None
    return {"state": RECORD_STATES.get(aka[0], "unknown"), "error": 0,
            "seconds": struct.unpack_from(">I", aka, 1)[0] if len(aka) >= 5 else 0}


def parse_record_event(amr):
    """AMR, sent after a record command or when the Falcon changes state by itself:
    u8 state, u16 error code (1001 = no SD card), u32 seconds recorded."""
    if not amr:
        return None
    return {"state": RECORD_STATES.get(amr[0], "unknown"),
            "error": struct.unpack_from(">H", amr, 1)[0] if len(amr) >= 3 else 0,
            "seconds": struct.unpack_from(">I", amr, 3)[0] if len(amr) >= 7 else 0}


RECORD_COMMANDS = {"start": 0, "pause": 1, "resume": 2, "stop": 3}
NO_BOUNDARY = 1070
# Why the Falcon refused to record (codes from its firmware and the XbotGo app).
RECORD_ERRORS = {1000: "the SD card is full (less than 1 GB free)", 1001: "no SD card in the Falcon",
                 1002: "the Falcon cannot use this SD card, it has to be formatted",
                 1003: "writing to the SD card failed", 1010: "the battery is too low",
                 1020: "the gimbal is locked", 1030: "the Falcon is busy (update, pitch scan or multi-camera mode)",
                 1040: "the Falcon is switching off", 1060: "the pitch is not marked",
                 NO_BOUNDARY: "no pitch boundary is set", 1080: "the Falcon is too hot", 1081: "the Falcon is too hot"}


def record_error(code):
    return None if not code else RECORD_ERRORS.get(code, f"error {code}")


def record_payload(command, boundary=False):
    """ALR. boundary on a start asks the Falcon to keep to its pitch boundary; it refuses the
    start with NO_BOUNDARY when none is set. The other commands ignore the flag."""
    return bytes([RECORD_COMMANDS[command], 1, 0, 1 if boundary else 0])


CALIBRATION_STATES = {0: "needed", 1: "busy", 2: "ok"}


def parse_calibration(payload):
    """CUA / CWR, the gimbal's self-centring: first byte 0 = not centred in this session (the
    motors rest until a sport mode is set), 1 = centring now, 2 = centred (seen on firmware 6.2.1)."""
    if not payload:
        return None
    return {"state": CALIBRATION_STATES.get(payload[0], "unknown"), "raw": payload.hex()}


def parse_sd(csa):
    """CSA: u8 mount state (0 no card, 1 ready, anything else: the Falcon wants it formatted),
    u32 total and u32 free, little-endian, in tenths of a GB. Older, shorter answers only say
    whether a card is there."""
    if not csa:
        return None
    if len(csa) < 9:
        present = any(csa)
        return {"present": present, "ready": present, "total_gb": None, "free_gb": None}
    total, free = struct.unpack_from("<II", csa, 1)
    return {"present": csa[0] != 0, "ready": csa[0] == 1, "total_gb": total / 10, "free_gb": free / 10}


# ---------------------------------------------------------------- protobuf (just enough)
def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _read_varint(buf, pos, end):
    """(value, next position) or None if truncated."""
    value = shift = 0
    while pos < end and shift < 64:
        b = buf[pos]
        pos += 1
        value |= (b & 0x7F) << shift
        if b < 0x80:
            return value, pos
        shift += 7
    return None


def pull_stream_params(ips, port, levels):
    """PullStreamParams for _startPushStream: where the Falcon should send, and what."""
    out = bytearray()
    for field, value in ((1, VIDEO_SSRC), (2, AUDIO_SSRC), (3, DATA_SSRC)):
        out += _varint(field << 3) + _varint(value)
    for ip in ips:
        raw = ip.encode()
        out += _varint(4 << 3 | 2) + _varint(len(raw)) + raw
    for w, h, fps, bps in levels:
        level = b"".join(_varint(f << 3) + _varint(v) for f, v in ((1, FORMAT_H264), (2, w), (3, h), (4, fps), (5, bps)))
        out += _varint(5 << 3 | 2) + _varint(len(level)) + level
    return bytes(out + _varint(6 << 3) + _varint(port))


def capture_topic(fid, controller, name):
    return f"capture/{fid}/{controller}/{name}"


def monitor_topic(controller, fid, name):
    return f"monitor/{controller}/{fid}/{name}"


# ---------------------------------------------------------------- RTP -> frames
class Depay:
    """Turns the Falcon's RTP packets (one per SRT message) into H.264 access units and AAC frames.

    Video: a packet starting 00 00 00 01 is raw Annex-B; otherwise a 2-byte prefix (type 28)
    is dropped and the rest appended. A frame ends when the RTP timestamp changes.
    Audio: one packet carries several AAC frames (two on firmware 6.2.1), each as
    varint length + header{payloadLength, timestamp µs, codecConfig} + raw AAC.

    on_video(nals, key_frame, pts_us, sps, pps)   nals without start codes, SPS/PPS/AUD/SEI removed
    on_audio(aac, pts_us, sample_rate, channels)
    RTP timestamps are milliseconds; both callbacks get microseconds.
    """

    def __init__(self, on_video, on_audio):
        self.on_video, self.on_audio = on_video, on_audio
        self.sps = self.pps = None
        self.video_frames = self.audio_frames = self.bytes_in = 0
        self._frame = bytearray()
        self._frame_ts = -1
        self._rate, self._channels = 48000, 2

    def push(self, packet):
        n = len(packet)
        if n < 12 or packet[0] & 0xC0 != 0x80:
            return
        self.bytes_in += n
        off = 12 + 4 * (packet[0] & 0x0F)
        if packet[0] & 0x10:
            if off + 4 > n:
                return
            off += 4 + 4 * struct.unpack_from(">H", packet, off + 2)[0]
        end = n - packet[-1] if packet[0] & 0x20 else n
        if off > end:
            return
        ts, ssrc = struct.unpack_from(">II", packet, 4)
        if ssrc == VIDEO_SSRC:
            self._video(packet[off:end], ts)
        elif ssrc == AUDIO_SSRC:
            self._audio(packet, off, end, ts)

    def flush(self):
        """Emit the frame being assembled (the next frame has begun, or a capture ended)."""
        if self._frame_ts >= 0 and self._frame:
            self._emit(bytes(self._frame), self._frame_ts)
        self.reset()

    def reset(self):
        """Forget the frame being assembled: a stream that is stopped ends in the middle of a
        frame, and half a frame is a decoding error for every reader."""
        self._frame = bytearray()
        self._frame_ts = -1

    def _video(self, payload, ts):
        if ts != self._frame_ts:
            self.flush()
            self._frame_ts = ts
        if payload[:4] == b"\0\0\0\1":
            self._frame += payload
        elif len(payload) > 2 and payload[0] & 0x1F == 28:
            self._frame += payload[2:]

    def _emit(self, unit, ts):
        keep, key = [], False
        for nal in split_annexb(unit):
            kind = nal[0] & 0x1F
            if kind == 7:
                self.sps = nal
            elif kind == 8:
                self.pps = nal
            elif kind in (6, 9):  # SEI, access unit delimiter
                pass
            else:
                key = key or kind == 5
                keep.append(nal)
        if keep:
            self.video_frames += 1
            self.on_video(keep, key, ts * 1000, self.sps, self.pps)

    def _audio(self, p, pos, end, rtp_ts):
        while pos < end:
            head = _read_varint(p, pos, end)
            if not head:
                return
            h_len, h_start = head
            h_end = h_start + h_len
            if h_len <= 0 or h_end > end:
                return
            length, pts_us = self._audio_header(p, h_start, h_end)
            f_end = h_end + length if length > 0 else end  # no length: the rest
            if f_end > end:
                return
            if f_end > h_end:  # a header without payload carries no frame
                self.audio_frames += 1
                self.on_audio(bytes(p[h_end:f_end]), pts_us if pts_us is not None else rtp_ts * 1000,
                              self._rate, self._channels)
            pos = f_end

    def _audio_header(self, p, pos, end):
        """AudioPayloadHeader{1 payloadLength, 2 timestamp µs, 3 codecConfig{2 sampleRate, 3 channels}}."""
        length, pts = 0, None
        while pos < end:
            key = _read_varint(p, pos, end)
            if not key:
                break
            field, wire = key[0] >> 3, key[0] & 7
            pos = key[1]
            if wire == 0:
                value = _read_varint(p, pos, end)
                if not value:
                    break
                pos = value[1]
                if field == 1:
                    length = value[0]
                elif field == 2:
                    pts = value[0]
            elif wire == 2:
                size = _read_varint(p, pos, end)
                if not size:
                    break
                sub, sub_end = size[1], size[1] + size[0]
                if field == 3:
                    self._codec_config(p, sub, min(sub_end, end))
                pos = sub_end
            else:
                break
        return length, pts

    def _codec_config(self, p, pos, end):
        while pos < end:
            key = _read_varint(p, pos, end)
            if not key:
                return
            field, wire = key[0] >> 3, key[0] & 7
            value = _read_varint(p, key[1], end)
            if not value:
                return
            if wire == 0:
                pos = value[1]
                if field == 2 and value[0]:
                    self._rate = value[0]
                elif field == 3 and value[0]:
                    self._channels = value[0]
            elif wire == 2:
                pos = value[1] + value[0]
            else:
                return


def split_annexb(data):
    """NAL units of an Annex-B buffer (3- or 4-byte start codes), without the start codes."""
    nals, start, i, n = [], -1, 0, len(data)
    while True:
        j = data.find(b"\0\0\1", i)
        if j < 0:
            break
        if start >= 0:
            stop = j - 1 if j > start and data[j - 1] == 0 else j  # 4-byte start code
            if stop > start:
                nals.append(bytes(data[start:stop]))
        start = i = j + 3
    if 0 <= start < n:
        nals.append(bytes(data[start:]))
    return nals


class Timeline:
    """Keeps timestamps increasing. The Falcon restarts its clock at 0 whenever the push stream
    is started again (stall, Wi-Fi dropout); audio and video share the clock, so one offset
    serves both. A jump of more than max_gap forward or max_back back counts as a restart."""

    def __init__(self, max_back_us=500_000, max_gap_us=5_000_000, resume_gap_us=40_000):
        self._back, self._gap, self._resume = max_back_us, max_gap_us, resume_gap_us
        self._offset, self._last = 0, None
        self.restarts = 0

    def map(self, pts_us):
        out = pts_us + self._offset
        if self._last is not None and (out < self._last - self._back or out > self._last + self._gap):
            self._offset = self._last + self._resume - pts_us
            out = pts_us + self._offset
            self.restarts += 1
        if self._last is None or out > self._last:
            self._last = out
        return out


# ---------------------------------------------------------------- frames -> MPEG-TS
_AAC_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)
_START = b"\0\0\0\1"
_AUD = _START + b"\x09\xf0"


def adts_header(size, sample_rate=48000, channels=2):
    """7-byte ADTS header for one raw AAC-LC frame of [size] bytes."""
    idx = _AAC_RATES.index(sample_rate) if sample_rate in _AAC_RATES else 3
    full = size + 7
    return bytes((0xFF, 0xF1, (1 << 6) | (idx << 2) | (channels >> 2),
                  ((channels & 3) << 6) | (full >> 11), (full >> 3) & 0xFF, ((full & 7) << 5) | 0x1F, 0xFC))


def _crc32_mpeg(data):
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if crc & 0x80000000 else (crc << 1) & 0xFFFFFFFF
    return crc


class TsMuxer:
    """Minimal MPEG-TS muxer for one H.264 and one AAC (ADTS) stream.

    MPEG-TS because the parameter sets travel in the stream: when the Falcon steps to another
    resolution, the SPS/PPS before the next key frame tell every reader. write(bytes) receives
    whole 188-byte packets. Timestamps in microseconds (already monotonic, see Timeline).
    """
    PMT_PID, VIDEO_PID, AUDIO_PID = 0x1000, 0x100, 0x101
    _BASE = 900_000  # 10 s head start so the clock reference (PCR) can run behind the PTS

    def __init__(self, write):
        self._write = write
        self._cc = {}
        self._started = False

    # --- tables
    def _section(self, table_id, table_ext, body):
        head = bytes((table_id,)) + struct.pack(">H", 0xB000 | (len(body) + 9)) + struct.pack(">H", table_ext) + b"\xc1\x00\x00"
        section = head + body
        return section + struct.pack(">I", _crc32_mpeg(section))

    def _pat(self):
        return self._section(0x00, 1, struct.pack(">HH", 1, 0xE000 | self.PMT_PID))

    def _pmt(self):
        streams = bytes((0x1B,)) + struct.pack(">HH", 0xE000 | self.VIDEO_PID, 0xF000) \
            + bytes((0x0F,)) + struct.pack(">HH", 0xE000 | self.AUDIO_PID, 0xF000)
        return self._section(0x02, 1, struct.pack(">HH", 0xE000 | self.VIDEO_PID, 0xF000) + streams)

    def _psi(self, pid, section):
        payload = b"\0" + section  # pointer field
        return self._packet(pid, payload[:184], True, None, pad=b"\xff")

    # --- packets
    def _packet(self, pid, chunk, start, pcr, pad=None):
        cc = self._cc.get(pid, 0)
        self._cc[pid] = (cc + 1) & 0x0F
        head = bytes((0x47, (0x40 if start else 0) | (pid >> 8), pid & 0xFF))
        if pad is not None:  # PSI: payload only, padded with 0xFF after the section
            return head + bytes((0x10 | cc,)) + chunk + pad * (184 - len(chunk))
        adaptation = b""
        if pcr is not None:
            base = pcr & 0x1FFFFFFFF
            adaptation = bytes((0x10, base >> 25, (base >> 17) & 0xFF, (base >> 9) & 0xFF, (base >> 1) & 0xFF,
                                ((base & 1) << 7) | 0x7E, 0))
        room = 184 - len(chunk)  # to fill with an adaptation field: length byte, flags (+PCR), stuffing
        if adaptation or room:
            if room == 1 and not adaptation:
                field = b"\0"  # adaptation_field_length 0: the length byte alone
            else:
                body = adaptation or b"\0"
                stuffing = room - 1 - len(body)
                field = bytes((len(body) + stuffing,)) + body + b"\xff" * stuffing
            return head + bytes((0x30 | cc,)) + field + chunk
        return head + bytes((0x10 | cc,)) + chunk

    def _pes(self, pid, stream_id, pts90, payload, pcr90=None, bounded=True):
        pts = pts90 & 0x1FFFFFFFF
        stamp = bytes((0x21 | ((pts >> 29) & 0x0E), (pts >> 22) & 0xFF, 0x01 | ((pts >> 14) & 0xFE),
                       (pts >> 7) & 0xFF, 0x01 | ((pts << 1) & 0xFE)))
        size = len(payload) + 8 if bounded else 0
        pes = b"\0\0\1" + bytes((stream_id,)) + struct.pack(">H", size if size <= 0xFFFF else 0) + b"\x80\x80\x05" + stamp + payload
        out, pos, first = bytearray(), 0, True
        while pos < len(pes):
            room = 184 - (8 if first and pcr90 is not None else 0)
            chunk = pes[pos:pos + room]
            out += self._packet(pid, chunk, first, pcr90 if first else None)
            pos += len(chunk)
            first = False
        return bytes(out)

    def _clock(self, pts_us):
        return self._BASE + pts_us * 9 // 100

    # --- frames
    def video(self, nals, key_frame, pts_us, sps, pps):
        """One access unit. Nothing is written before the first key frame with SPS and PPS."""
        if not self._started:
            if not (key_frame and sps and pps):
                return
            self._started = True
        unit = bytearray(_AUD)
        out = bytearray()
        if key_frame:
            out += self._psi(0, self._pat()) + self._psi(self.PMT_PID, self._pmt())
            if sps and pps:
                unit += _START + sps + _START + pps
        for nal in nals:
            unit += _START + nal
        pts = self._clock(pts_us)
        out += self._pes(self.VIDEO_PID, 0xE0, pts, bytes(unit), pcr90=pts - 9000, bounded=False)
        self._write(bytes(out))

    def audio(self, aac, pts_us, sample_rate, channels):
        if not self._started:
            return
        frame = adts_header(len(aac), sample_rate, channels) + aac
        self._write(self._pes(self.AUDIO_PID, 0xC0, self._clock(pts_us), frame))


class Output:
    """The camera slot's input on the media server: MPEG-TS written to whatever open() returns
    (an object with write(bytes), alive(), close() and a dropped counter).

    A new picture format (another resolution: the quality was changed, or the Falcon stepped
    down its ladder) starts a new publication. Readers then see a camera that reconnected,
    which all of them handle. A stream that changes size under them is not handled: the
    program relay lost its sound for ten seconds and was replaced (measured on air), and a
    camera's own recording became one file with two picture sizes.
    """

    def __init__(self, open_writer):
        self._open = open_writer
        self._writer = self._mux = self._sps = None
        self._need_key = False
        self.dropped = 0        # chunks the media server did not take, over all publications
        self.publications = 0

    def alive(self):
        """False once the media server closed the input (nothing published yet counts as alive)."""
        return self._writer is None or self._writer.alive()

    def resync(self):
        """The Falcon starts its stream again: pictures before its next key frame build on
        frames nobody received, so they are left out."""
        self._need_key = True

    def video(self, nals, key_frame, pts_us, sps, pps):
        if self._need_key and not key_frame:
            return
        self._need_key = False
        if key_frame and sps and pps and (self._writer is None or sps != self._sps):
            self.close()
            self._writer = self._open()
            self._mux = TsMuxer(self._writer.write)
            self._sps = sps
            self.publications += 1
        if self._mux:
            self._mux.video(nals, key_frame, pts_us, sps, pps)

    def audio(self, aac, pts_us, sample_rate, channels):
        if self._mux:
            self._mux.audio(aac, pts_us, sample_rate, channels)

    def close(self):
        """End the publication (the slot goes offline); the next key frame starts a new one."""
        writer, self._writer, self._mux, self._sps = self._writer, None, None, None
        if writer:
            self.dropped += writer.dropped
            writer.close()

    def dropped_now(self):
        return self.dropped + (self._writer.dropped if self._writer else 0)
