"""XbotGo Falcon as a camera without a phone: find it, pull its live stream, publish it to a slot.

The Falcon films and tracks on its own. Over its MQTT broker we ask it to push its stream to an
SRT listener here (see falcon.py for the protocol); the packets become an MPEG-TS stream that
is published to MediaMTX over SRT, unchanged (no re-encoding, no ffmpeg), so the slot looks
like any other camera.

One FalconCamera = one Falcon feeding one camera slot. It runs its own threads, reconnects by
itself (Falcon switched off, Wi-Fi dropout, stalled stream) and reports through status().
Needs libsrt (the library ffmpeg already uses) and paho-mqtt.
"""
import ctypes
import ctypes.util
import ipaddress
import queue
import socket
import struct
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import falcon

try:
    import paho.mqtt.client as mqtt
except ImportError:  # the dashboard runs without it; Falcon cameras then report why they cannot start
    mqtt = None

SRT_BASE_PORT = 61016
# libsrt socket options (srt.h) and the "connected" socket state
_SRTO_SNDSYN, _SRTO_RCVSYN, _SRTO_RCVTIMEO, _SRTO_LATENCY, _SRTO_PASSPHRASE = 1, 2, 14, 23, 26
_SRTO_CONNTIMEO, _SRTO_STREAMID, _SRTO_PAYLOADSIZE = 36, 46, 49
_SRTS_CONNECTED = 5


# ---------------------------------------------------------------- libsrt
class _SockAddr(ctypes.Structure):
    _fields_ = [("family", ctypes.c_ushort), ("port", ctypes.c_ushort), ("addr", ctypes.c_uint32), ("zero", ctypes.c_char * 8)]


_srt = None
_srt_lock = threading.Lock()


def _libsrt():
    """The SRT library, loaded once. None when it is not installed."""
    global _srt
    with _srt_lock:
        if _srt is None:
            for name in (ctypes.util.find_library("srt-gnutls"), ctypes.util.find_library("srt"),
                         "libsrt-gnutls.so.1.5", "libsrt.so.1.5", "libsrt.so.1"):
                if not name:
                    continue
                try:
                    lib = ctypes.CDLL(name)
                except OSError:
                    continue
                lib.srt_getlasterror_str.restype = ctypes.c_char_p
                lib.srt_startup()
                lib.srt_setloglevel(0)  # quiet: the Falcon's FEC makes libsrt log on every lost packet; errors reach us as return values
                _srt = lib
                break
            else:
                _srt = False
        return _srt or None


def available():
    """None when Falcon cameras can run, else what is missing."""
    if mqtt is None:
        return "The Python package paho-mqtt is missing (pip install paho-mqtt)"
    if _libsrt() is None:
        return "The SRT library (libsrt) is missing; it comes with ffmpeg on most systems"
    return None


class SrtListener:
    """An SRT listener that takes one caller (the Falcon) at a time."""

    def __init__(self, base_port=SRT_BASE_PORT, tries=20):
        self._lib = _libsrt()
        self.port = None
        self._sock = None
        for port in range(base_port, base_port + tries):
            sock = self._lib.srt_create_socket()
            addr = _SockAddr(socket.AF_INET, socket.htons(port), 0)
            if sock >= 0 and self._lib.srt_bind(sock, ctypes.byref(addr), ctypes.sizeof(addr)) >= 0 \
                    and self._lib.srt_listen(sock, 1) >= 0:
                self._sock, self.port = sock, port
                break
            if sock >= 0:
                self._lib.srt_close(sock)
        if self._sock is None:
            raise OSError(f"no free port for the Falcon's video ({base_port}–{base_port + tries - 1})")
        # Non-blocking accept: a blocking srt_accept has no timeout, and we must be able to ask
        # the Falcon again when it does not come.
        self._flag(self._sock, _SRTO_RCVSYN, 0)

    def _flag(self, sock, option, value):
        self._lib.srt_setsockflag(sock, option, ctypes.byref(ctypes.c_int(value)), 4)

    def accept(self, timeout_s):
        """The caller's socket, or None after the timeout (or when closed)."""
        end = time.monotonic() + timeout_s
        while True:
            sock = self._sock
            if sock is None:
                return None
            addr, size = _SockAddr(), ctypes.c_int(ctypes.sizeof(_SockAddr))
            peer = self._lib.srt_accept(sock, ctypes.byref(addr), ctypes.byref(size))
            if peer >= 0:
                break
            if time.monotonic() >= end:
                return None
            time.sleep(0.05)
        self._flag(peer, _SRTO_RCVSYN, 1)
        self._flag(peer, _SRTO_RCVTIMEO, 3000)
        return peer

    def receive(self, peer, buffer):
        """Bytes of the next message, or None on timeout / end of the connection."""
        n = self._lib.srt_recvmsg(peer, buffer, len(buffer))
        return buffer.raw[:n] if n > 0 else None

    def close_peer(self, peer):
        if peer is not None and peer >= 0:
            self._lib.srt_close(peer)

    def close(self):
        sock, self._sock = self._sock, None
        if sock is not None:
            self._lib.srt_close(sock)


# ---------------------------------------------------------------- MQTT
class Link:
    """MQTT connection to a Falcon's broker (QoS 0 only). Raises OSError when it cannot connect."""

    def __init__(self, host, timeout=5):
        if mqtt is None:
            raise OSError("paho-mqtt is not installed")
        self.host = host
        self._handlers = {}
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="mcc-" + uuid.uuid4().hex[:8])
        self._client.on_message = self._on_message
        self._connected = threading.Event()
        self._dead = False
        self._client.on_connect = lambda *a: self._connected.set()
        self._client.on_disconnect = self._on_disconnect
        try:
            self._client.connect(host, falcon.MQTT_PORT, keepalive=15)
        except (OSError, ValueError) as exc:
            raise OSError(f"no MQTT connection to {host}: {exc}") from exc
        self._client.loop_start()
        if not self._connected.wait(timeout):
            self.close()
            raise OSError(f"no MQTT connection to {host}")

    def _on_disconnect(self, *args):
        # A dropped link stays dropped: paho would reconnect by itself, but without our
        # subscriptions (connected yet deaf). The owner opens a new one instead.
        self._dead = True
        self._connected.clear()

    @property
    def connected(self):
        return self._connected.is_set() and not self._dead

    def _on_message(self, client, userdata, message):
        for pattern, handler in list(self._handlers.items()):
            if mqtt.topic_matches_sub(pattern, message.topic):
                try:
                    handler(message.topic, bytes(message.payload))
                except Exception:  # a handler must never end the network loop
                    pass

    def subscribe(self, pattern, handler):
        self._handlers[pattern] = handler
        self._client.subscribe(pattern)

    def unsubscribe(self, pattern):
        self._handlers.pop(pattern, None)
        self._client.unsubscribe(pattern)

    def publish(self, topic, payload=b""):
        self._client.publish(topic, payload)

    def request(self, topic, answer_topic, payload, timeout=3):
        """Publish and wait for the first message on answer_topic; None on timeout."""
        box = queue.Queue(1)
        self.subscribe(answer_topic, lambda t, p: box.empty() and box.put(p))
        try:
            self.publish(topic, payload)
            return box.get(timeout=timeout)
        except queue.Empty:
            return None
        finally:
            self.unsubscribe(answer_topic)

    def close(self):
        try:
            self._client.loop_stop()
            self._client.disconnect()
        except Exception:
            pass


# ---------------------------------------------------------------- finding Falcons
def local_ip_towards(host):
    """This computer's address on the route to host (announced to the Falcon as SRT target)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((host, falcon.MQTT_PORT))
        return probe.getsockname()[0]
    finally:
        probe.close()


def identify(host, timeout=3):
    """What answers at host: {"host", "id", "firmware", ...} for a Falcon, else None.
    The version answer carries the CPU serial, and the id is computed from it."""
    try:
        link = Link(host, timeout=timeout)
    except OSError:
        return None
    try:
        info = falcon.parse_version(link.request("AZR", "AZA", b"\x01", timeout) or b"")
        return {"host": host, **info} if info and info["id"] else None
    finally:
        link.close()


def _port_open(host, timeout=0.6):
    try:
        with socket.create_connection((host, falcon.MQTT_PORT), timeout):
            return True
    except OSError:
        return False


def discover(networks, known_hosts=(), max_hosts=1024):
    """Falcons on the given IPv4 networks ("192.168.1.0/24", …): every host with an open MQTT
    port is asked who it is. known_hosts are tried first. Takes a few seconds per /24."""
    hosts, seen = [], set()
    for host in known_hosts:
        if host and host not in seen:
            seen.add(host)
            hosts.append(host)
    for net in networks:
        try:
            network = ipaddress.ip_network(net, strict=False)
        except ValueError:
            continue
        if network.version != 4 or network.num_addresses > max_hosts + 2:
            continue
        for address in network.hosts():
            if str(address) not in seen:
                seen.add(str(address))
                hosts.append(str(address))
    with ThreadPoolExecutor(max_workers=64) as pool:
        open_hosts = [h for h, ok in zip(hosts, pool.map(_port_open, hosts)) if ok]
        found = [f for f in pool.map(identify, open_hosts) if f]
    unique = {}
    for f in found:
        unique.setdefault(f["id"], f)
    return list(unique.values())


# ---------------------------------------------------------------- one Falcon -> one camera slot
class FalconCamera:
    """Pulls one Falcon's stream and publishes it to the media server: publish is
    (host, port, stream_id, passphrase) of its SRT input, e.g. ("127.0.0.1", 8890, "publish:cam3", "").

    host may be empty: the Falcon is then looked up by id through find(fid) -> host or None,
    a function the dashboard supplies (it knows the networks). on_change() is called from
    worker threads whenever status() changed in a way worth showing.
    """
    STALL_S = 3            # no packet for this long: ask for the stream again
    ACCEPT_S = 5           # the Falcon did not connect for this long: ask again
    MAX_MISSES = 2         # asked this often in vain: start a fresh session (the Falcon forgets
                           # its controller when its Wi-Fi drops, and then ignores the request)

    def __init__(self, cam, fid, host, quality, publish, find=None, on_change=None):
        self.cam, self.fid, self.host = cam, fid, host
        self.quality = quality if quality in falcon.QUALITIES else falcon.DEFAULT_QUALITY
        self._publish, self._find, self._on_change = publish, find, on_change or (lambda: None)
        self._controller = ""
        self._running = False
        self._lock = threading.Lock()
        self._status = {"state": "off", "text": "", "host": host, "id": fid}
        self._link = self._listener = self._peer = self._proc = None
        self._threads = []
        self._restart = threading.Event()   # quality changed: ask for the stream again
        self._rate = (0, time.monotonic(), 0, 0)  # bytes, time, frames at the last measurement
        self._boundary_start = 0.0          # time of a start that asked for the pitch boundary (0 = none)
        self._record_answer = threading.Event()

    # --- public
    def start(self):
        if self._running:
            return
        self._running = True
        thread = threading.Thread(target=self._run, daemon=True, name=f"falcon-{self.cam}")
        self._threads = [thread]
        thread.start()

    def stop(self):
        """Ends everything; returns at once (the worker tells the Falcon and frees the port)."""
        self._running = False
        self._restart.set()
        listener, peer = self._listener, self._peer
        if listener:
            threading.Thread(target=lambda: (listener.close_peer(peer), listener.close()), daemon=True).start()
        self._set(state="off", text="")

    def join(self, timeout):
        """Wait until the worker has told the Falcon and freed the port (after stop())."""
        for thread in self._threads[:1]:
            thread.join(timeout)

    def status(self):
        with self._lock:
            return dict(self._status)

    def set_quality(self, quality):
        if quality in falcon.QUALITIES and quality != self.quality:
            self.quality = quality
            self._restart.set()

    def set_mode(self, mode):
        """Switch the sport mode; (ok, text). Blocks for up to 5 s."""
        link = self._link
        if not link or not link.connected:
            return False, "The Falcon is not connected"
        answer = link.request("AVR", "AVA", falcon.set_mode_payload(mode), 5)
        if answer and answer[0] == 1:
            self._refresh_modes(link)
            return True, f"Mode set: {falcon.mode_label(mode)}"
        return False, "The Falcon did not accept the mode"

    RECORD_ANSWER_S = 6

    def record(self, command):
        """SD recording on the Falcon itself: start, pause, resume or stop; (ok, text).
        Blocks until the Falcon has answered, RECORD_ANSWER_S at most."""
        link = self._link
        if command not in falcon.RECORD_COMMANDS:
            return False, "Unknown recording command"
        if not link or not link.connected:
            return False, "The Falcon is not connected"
        start = command == "start"
        if start:
            sd = self.status().get("sd")
            if sd and not sd["present"]:
                return False, "There is no SD card in the Falcon"
        self._record_answer.clear()
        # A start first asks for the pitch boundary; without one the Falcon refuses and the
        # start is sent again without it (see _record_event).
        self._boundary_start = time.monotonic() if start else 0.0
        link.publish("ALR", falcon.record_payload(command, boundary=start))
        link.publish("AKR", b"\x01")
        if not self._record_answer.wait(self.RECORD_ANSWER_S):
            return False, "The Falcon did not answer"
        record = self.status().get("record") or {}
        problem = falcon.record_error(record.get("error"))
        if problem:
            return False, "The Falcon cannot record: " + problem
        return True, {"start": "SD recording started", "pause": "SD recording paused",
                      "resume": "SD recording continues", "stop": "SD recording stopped"}[command]

    def recenter(self):
        """The gimbal finds its mechanical centre again: the motors sweep, so the camera must be
        free to move. Not while it records (the sweep would be in the file)."""
        link = self._link
        if not link or not link.connected:
            return False, "The Falcon is not connected"
        if (self.status().get("record") or {}).get("state") in ("recording", "paused", "countdown"):
            return False, "Stop the SD recording first"
        link.publish("CVR", b"\x01")
        link.publish("CUR", b"\x01")
        return True, "The Falcon centres its gimbal: keep it free to move"

    # --- internals
    def _record_event(self, payload):
        """AMR: the answer to a record command, or a change the Falcon reports by itself."""
        record = falcon.parse_record_event(payload)
        if not record:
            return
        asked, link = self._boundary_start, self._link
        if record["error"] or record["state"] != "idle":
            self._boundary_start = 0.0      # this is the answer to the start
        if record["error"] == falcon.NO_BOUNDARY and asked and time.monotonic() - asked < 5 and link:
            link.publish("ALR", falcon.record_payload("start"))
            return
        self._set(record=record)
        self._record_answer.set()

    def _record_state(self, payload):
        """AKA carries no error code: a refusal stays shown until the next command."""
        record = falcon.parse_record_state(payload)
        if not record:
            return
        before = self.status().get("record") or {}
        if record["state"] == "idle" and before.get("state") == "idle" and before.get("error"):
            record["error"] = before["error"]
        self._set(record=record)

    def _set(self, **changes):
        with self._lock:
            before = dict(self._status)
            self._status.update(changes)
            changed = self._status != before
        if changed:
            try:
                self._on_change()
            except Exception:
                pass

    def _cap(self, name):
        return falcon.capture_topic(self.fid, self._controller, name)

    def _run(self):
        problem = available()
        if problem:
            self._set(state="error", text=problem)
            return
        while self._running:
            try:
                self._session()
            except Exception as exc:  # network errors and anything unexpected: say so, try again
                if self._running:
                    self._set(state="error", text=str(exc) or exc.__class__.__name__)
            finally:
                self._cleanup()
            self._wait(3)

    def _wait(self, seconds):
        end = time.monotonic() + seconds
        while self._running and time.monotonic() < end:
            time.sleep(0.1)

    def _resolve(self):
        """The Falcon's address: the saved one if it still answers as this Falcon, else a search."""
        if self.host:
            info = identify(self.host)
            if info and info["id"] == self.fid:
                return info
        if self._find:
            self._set(state="searching", text=f"Looking for {self.fid} on the network …")
            host = self._find(self.fid)
            if host:
                info = identify(host)
                if info and info["id"] == self.fid:
                    return info
        return None

    def _session(self):
        info = self._resolve()
        if not info:
            self._set(state="searching", text=f"{self.fid} not found: is it switched on and on this network?")
            return
        self.host = info["host"]
        self._controller = uuid.uuid4().hex  # a new controller for every session
        self._set(state="connecting", text="Connecting …", host=self.host, firmware=info["firmware"])
        link = self._link = Link(self.host)
        link.subscribe("AJR", lambda t, p: self._set(battery=falcon.parse_battery(p)))
        link.subscribe("AKA", lambda t, p: self._record_state(p))
        link.subscribe("AMR", lambda t, p: self._record_event(p))
        link.subscribe("CSA", lambda t, p: self._set(sd=falcon.parse_sd(p)))
        for topic in ("CWR", "CUA"):  # pushed by the Falcon, and the answer to CUR
            link.subscribe(topic, lambda t, p: self._set(calibration=falcon.parse_calibration(p)))
        link.publish("CUR", b"\x01")
        connack = threading.Event()
        link.subscribe(falcon.monitor_topic(self._controller, self.fid, "#"),
                       lambda t, p: t.endswith("/_connack") and connack.set())
        self._refresh_modes(link)

        listener = self._listener = SrtListener()
        my_ip = local_ip_towards(self.host)
        link.publish(self._cap("_connect"), falcon.CONNECT_PAYLOAD)
        if not connack.wait(5):
            self._set(state="error", text="The Falcon did not answer: is another app (XbotGo, Matchday Camera) connected to it?")
            return
        keeper = threading.Thread(target=self._keep_alive, args=(link,), daemon=True, name=f"falcon-{self.cam}-keep")
        keeper.start()
        self._threads.append(keeper)

        timeline = falcon.Timeline()
        output = self._proc = falcon.Output(lambda: Publisher(*self._publish))
        misses = 0
        buffer = ctypes.create_string_buffer(4096)
        while self._running and link.connected:
            self._restart.clear()
            link.publish(self._cap("_startPushStream"),
                         falcon.pull_stream_params([my_ip], listener.port, falcon.QUALITIES[self.quality]))
            self._set(state="waiting", text="Waiting for the Falcon's picture …")
            peer = self._peer = listener.accept(self.ACCEPT_S)
            if peer is None:
                # Not coming (yet): the slot goes offline instead of holding a frozen picture,
                # and the Falcon is asked again.
                output.close()
                self._set(kbps=0, fps=0)
                misses += 1
                if misses >= self.MAX_MISSES:
                    self._set(state="connecting", text="The Falcon stopped sending, connecting again …")
                    return
                continue
            misses = 0
            if not output.alive():
                output.close()
            output.resync()
            depay = falcon.Depay(lambda n, k, t, s, p: output.video(n, k, timeline.map(t), s, p),
                                 lambda a, t, r, c: output.audio(a, timeline.map(t), r, c))
            self._set(state="live", text="")
            self._rate = (0, time.monotonic(), 0, 0)
            try:
                while self._running and link.connected and not self._restart.is_set():
                    packet = listener.receive(peer, buffer)
                    if packet is None:
                        break  # stalled for STALL_S or closed
                    depay.push(packet)
                    self._measure(depay, output)
                    if not output.alive():
                        raise OSError("the media server closed the camera's input")
            finally:
                depay.reset()  # the last frame is cut off by the stop
                listener.close_peer(peer)
                self._peer = None
                link.publish(self._cap("_stopPushStream"))
            time.sleep(0.5)  # the Falcon needs a moment between stop and the next start
        if self._running and not link.connected:
            self._set(state="connecting", text="Connection to the Falcon lost, reconnecting …")

    def _measure(self, depay, output):
        now = time.monotonic()
        last_bytes, last_time, last_frames, _ = self._rate
        if now - last_time >= 2:
            self._rate = (depay.bytes_in, now, depay.video_frames, 0)
            self._set(kbps=round((depay.bytes_in - last_bytes) * 8 / (now - last_time) / 1000),
                      fps=round((depay.video_frames - last_frames) / (now - last_time)),
                      dropped=output.dropped_now())

    def _keep_alive(self, link):
        n = 0
        while self._running and self._link is link and link.connected:
            link.publish(self._cap("_keepPushStream"))
            if n % 2 == 0:
                link.publish(self._cap("_ping"))
            if n % 3 == 0:  # about every 6 s
                link.publish("CTR", b"\x01")
                link.publish("AKR", b"\x01")
                link.publish("CSR", b"\x01")
            if n % 15 == 14:
                self._refresh_modes(link)
            n += 1
            time.sleep(2)

    def _refresh_modes(self, link):
        answer = link.request("BPR", "BPA", b"\x03", 3)
        modes = falcon.parse_modes(answer) if answer else None
        if modes:
            self._set(mode=modes["current"], modes=modes["supported"])

    def _cleanup(self):
        link, listener, proc = self._link, self._listener, self._proc
        self._link = self._listener = self._proc = None
        if link:
            try:  # free the Falcon: it serves one controller at a time
                link.publish(self._cap("_stopPushStream"))
                link.publish(self._cap("_disconnect"))
                time.sleep(0.2)
            except Exception:
                pass
            link.close()
        if listener:
            listener.close_peer(self._peer)
            listener.close()
        self._peer = None
        if proc:
            proc.close()
        if self._running:
            self._set(kbps=0, fps=0)


class Publisher:
    """Publishes our MPEG-TS to the media server over SRT (the way the phones publish), without
    ffmpeg. Sending never blocks the receive loop: when the server cannot take data, it is
    dropped (counted) rather than queued."""
    CHUNK = 7 * 188  # one SRT live packet

    def __init__(self, host, port, stream_id, passphrase="", latency_ms=120):
        self._lib = _libsrt()
        self.dropped = 0
        self._pending = bytearray()
        sock = self._lib.srt_create_socket()
        if sock < 0:
            raise OSError("could not create an SRT socket")
        self._sock = sock
        for option, value in ((_SRTO_LATENCY, latency_ms), (_SRTO_PAYLOADSIZE, self.CHUNK), (_SRTO_CONNTIMEO, 3000)):
            self._lib.srt_setsockflag(sock, option, ctypes.byref(ctypes.c_int(value)), 4)
        for option, text in ((_SRTO_STREAMID, stream_id), (_SRTO_PASSPHRASE, passphrase)):
            if text:
                raw = text.encode()
                self._lib.srt_setsockflag(sock, option, raw, len(raw))
        addr = _SockAddr(socket.AF_INET, socket.htons(port), struct.unpack("<I", socket.inet_aton(host))[0])
        if self._lib.srt_connect(sock, ctypes.byref(addr), ctypes.sizeof(addr)) < 0:
            reason = (self._lib.srt_getlasterror_str() or b"").decode("utf-8", "replace")
            self.close()
            raise OSError(f"the media server did not accept the Falcon's picture ({reason})")
        self._lib.srt_setsockflag(sock, _SRTO_SNDSYN, ctypes.byref(ctypes.c_int(0)), 4)  # never block

    def alive(self):
        return self._sock is not None and self._lib.srt_getsockstate(self._sock) == _SRTS_CONNECTED

    def write(self, data):
        """Whole 188-byte packets; sent in SRT-sized chunks, the rest with the frame's end."""
        if self._sock is None:
            return
        self._pending += data
        while self._pending:
            chunk = bytes(self._pending[:self.CHUNK])
            del self._pending[:self.CHUNK]
            if self._lib.srt_send(self._sock, chunk, len(chunk)) < 0:
                self.dropped += 1

    def close(self):
        sock, self._sock = self._sock, None
        if sock is not None:
            self._lib.srt_close(sock)
