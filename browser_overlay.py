"""Render Score67's existing OBS page to transparent frames for the output encoder."""
import errno
import fcntl
import os
import re
import stat
import struct
import tempfile
import threading
import time
import zlib
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

def _default_frame_path():
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return shm / "mcc-score67-overlay.png"
    return Path(__file__).resolve().parent / "data" / "score67-overlay.png"


FRAME_PATH = _default_frame_path()
WIDTH, HEIGHT = 1920, 1080


def normalize_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError('Paste a Score67 OBS overlay link (up to 2048 characters)')
    value = value.strip()
    if not value:
        return ''
    url = urlsplit(value)
    if (url.scheme != 'https' or url.hostname not in ('score67.de', 'www.score67.de')
            or url.username or url.password or url.port not in (None, 443)
            or url.fragment or any(ord(c) < 32 for c in value)):
        raise ValueError('Use an HTTPS OBS overlay link from score67.de')
    match = re.fullmatch(r'/s/([A-Za-z0-9_-]+)(?:/overlay)?/?', url.path)
    if not match:
        raise ValueError('Use the Score67 “Copy OBS overlay link” link: /s/your-board/overlay')
    query = urlencode([(k, v) for k, v in parse_qsl(url.query, keep_blank_values=True) if k != 'preview'])
    return urlunsplit(('https', url.netloc, f'/s/{match[1]}/overlay', query, ''))


def rgba_png(compressed):
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', WIDTH, HEIGHT, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', compressed) + chunk(b'IEND', b''))


def transparent_png():
    return rgba_png(zlib.compress(bytes((WIDTH * 4 + 1) * HEIGHT)))


BLANK = transparent_png()


def write_frame(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix='.png')
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(data)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


FIFO_PATH = FRAME_PATH.with_name(FRAME_PATH.stem + '.fifo')
F_SETPIPE_SZ = 1031          # Linux fcntl: pipe buffer size


GRAPHIC_HOLD_S = 0.3   # a new scoreboard picture waits this long for the mini-pitch drawn on it


class OverlayFeeder:
    """Feeds the current overlay PNG to the encoder through a FIFO (ffmpeg -f image2pipe).

    A looped image file (image2 -loop 1 -re) produces overlay frames in real time from the
    moment ffmpeg starts; every frame made while the camera stream was still connecting
    waited in a queue, so score updates reached the stream about 10 s late. Here ffmpeg
    pulls: the writer blocks as soon as the (minimal) pipe is full, so at most about one
    picture waits, whenever the main picture started. If the feeder stops, ffmpeg sees the
    end of the overlay and keeps the main picture (overlay eof_action=pass).
    """

    def __init__(self, frame_path=FRAME_PATH, fifo_path=FIFO_PATH):
        self.frame_path, self.fifo_path = Path(frame_path), Path(fifo_path)
        self._thread = None
        self._stop = threading.Event()
        self._data, self._mtime, self._changed = BLANK, None, 0.0
        self.graphic = None  # (base mtime, monotonic expiry, composited PNG, program guard, frame time)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.fifo_path.parent.mkdir(parents=True, exist_ok=True)
        if self.fifo_path.exists() and not stat.S_ISFIFO(self.fifo_path.stat().st_mode):
            self.fifo_path.unlink()
        if not self.fifo_path.exists():
            os.mkfifo(self.fifo_path, 0o600)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name='overlay-feeder')
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _current(self):
        """The newest rendered PNG (re-read only when the file changed)."""
        try:
            mtime = self.frame_path.stat().st_mtime_ns
            if mtime != self._mtime:
                self._data, self._mtime = self.frame_path.read_bytes(), mtime
                self._changed = time.monotonic()
        except OSError:
            pass
        graphic = self.graphic
        now = time.monotonic()
        if graphic and now < graphic[1] and graphic[3]():
            # A running match clock changes the scoreboard every second. Without the short hold
            # the mini-pitch would blink each time, until it is drawn on the new scoreboard.
            # An emptied overlay (hidden, replay) is shown at once.
            if graphic[0] == self._mtime or (now - self._changed < GRAPHIC_HOLD_S and self._data != BLANK):
                return graphic[2]
        return self._data

    def _run(self):
        while not self._stop.is_set():
            try:
                # Non-blocking open fails with ENXIO until ffmpeg has opened the FIFO for reading.
                fd = os.open(self.fifo_path, os.O_WRONLY | os.O_NONBLOCK)
            except OSError as exc:
                if exc.errno not in (errno.ENXIO, errno.ENOENT):
                    time.sleep(1)
                self._stop.wait(0.1)
                continue
            try:
                os.set_blocking(fd, True)
                try:
                    fcntl.fcntl(fd, F_SETPIPE_SZ, 4096)     # the smallest pipe: no frames queue up here
                except OSError:
                    pass
                while not self._stop.is_set():
                    data = memoryview(self._current())
                    while data:
                        data = data[os.write(fd, data):]     # blocks until ffmpeg wants more
            except (BrokenPipeError, OSError):
                pass                                        # the encoder stopped: wait for the next one
            finally:
                os.close(fd)


def ensure_frame(path=FRAME_PATH):
    if not Path(path).exists():
        write_frame(path, BLANK)


class BrowserOverlay:
    def __init__(self, path=FRAME_PATH):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._url = ''
        self._generation = 0
        self._state = {'state': 'off', 'message': '', 'updated_at': 0.0}
        self._thread = None
        self._suspended = False
        self._last = BLANK

    def configure(self, source, visible, url):
        desired = url if source == 'score67' and visible else ''
        with self._lock:
            if desired == self._url:
                return
            self._url = desired
            self._generation += 1
            # Clear immediately; an old in-flight screenshot may never restore this frame.
            self._last = BLANK
            write_frame(self.path, BLANK)
            self._state = {'state': 'loading' if desired else 'off', 'message': '', 'updated_at': time.time()}
            self._wake.set()

    def suspend(self, suspended):
        """Hide the overlay (during an instant replay) without stopping the renderer."""
        with self._lock:
            self._suspended = bool(suspended)
            write_frame(self.path, BLANK if suspended else self._last)

    def status(self):
        with self._lock:
            return dict(self._state)

    def start(self):
        write_frame(self.path, BLANK)
        self._thread = threading.Thread(target=self._run, daemon=True, name='score67-renderer')
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=12)
        write_frame(self.path, BLANK)

    def _publish(self, generation, frame, state, message=''):
        with self._lock:
            if generation != self._generation or self._stop.is_set():
                return False
            # Replacing an identical PNG invalidates the prepared tactical layer
            # and causes a one-frame flicker. Keep health updates independent.
            if not self._suspended and (frame != self._last or not self.path.exists()):
                write_frame(self.path, frame)
            self._last = frame
            self._state = {'state': state, 'message': message, 'updated_at': time.time()}
            return True

    def _run(self):
        runtime = browser = page = None
        current = -1
        while not self._stop.is_set():
            self._wake.clear()
            with self._lock:
                url, generation = self._url, self._generation
            try:
                if generation != current:
                    if browser:
                        browser.close()
                    browser = page = None
                    current = generation
                if not url:
                    self._wake.wait(2)
                    continue
                if not page:
                    from playwright.sync_api import sync_playwright
                    if runtime is None:
                        runtime = sync_playwright().start()
                    browser = runtime.chromium.launch(headless=True, timeout=10000)
                    page = browser.new_page(viewport={'width': WIDTH, 'height': HEIGHT}, device_scale_factor=1)
                    page.set_default_timeout(3000)
                    health = {'received': 0, 'failed': False, 'script_error': False}
                    def response_received(response, health=health):
                        if re.fullmatch(r'/api/s/[^/]+/state', urlsplit(response.url).path):
                            health['failed'] = response.status != 200
                            if not health['failed']:
                                health['received'] = time.monotonic()
                    page.on('response', response_received)
                    page.on('pageerror', lambda error, health=health: health.update(script_error=True))
                    loaded_at = time.monotonic()
                    response = page.goto(url, wait_until='domcontentloaded', timeout=10000)
                    if not response or response.status != 200 or not page.locator('body.overlay #scoreboard').count():
                        raise ValueError('Overlay unavailable')
                frame = page.screenshot(omit_background=True, timeout=3000)
                if health['failed'] or health['script_error']:
                    raise ValueError('Score67 state unavailable')
                age = time.monotonic() - (health['received'] or loaded_at)
                if not health['received']:
                    if age > 10:
                        raise ValueError('Score67 state unavailable')
                    self._publish(generation, BLANK, 'loading')
                elif age > 45:
                    self._publish(generation, frame, 'stale', 'Score67 connection interrupted — showing last received scores. Reconnecting automatically.')
                else:
                    self._publish(generation, frame, 'ready')
                self._wake.wait(.5)
            except Exception:
                # Browser errors can contain the private access key: never expose their text.
                self._publish(generation, BLANK, 'error',
                              'Score67 overlay unavailable. Check the OBS link, internet connection and Chromium installation. Retrying automatically.')
                if browser:
                    try:
                        browser.close()
                    except Exception:
                        pass
                browser = page = None
                if runtime:
                    try:
                        runtime.stop()
                    except Exception:
                        pass
                    runtime = None
                self._wake.wait(5)
        if runtime:
            try:
                runtime.stop()
            except Exception:
                pass
