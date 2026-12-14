"""One private, replaceable group of JPEGs for the separate detector process."""
import json
import threading
import os
from pathlib import Path
import tempfile
import time

_directory = None
_lock = threading.Lock()


def path():
    global _directory
    with _lock:
        if _directory is None:
            root = "/dev/shm" if os.path.isdir("/dev/shm") else None
            _directory = tempfile.TemporaryDirectory(prefix="matchday-", dir=root)
    return Path(_directory.name) / 'frames'


def read(filename, known=None):
    """The newest group: (header, {camera: jpeg}). known = (session, tick) the caller already
    has: for that group the pictures are not read again and come back as None."""
    if not filename:
        return None
    try:
        with open(filename, 'rb') as f:
            meta = json.loads(f.readline())
            if not 0 <= time.monotonic() - meta['mono'] < .6:
                return None
            if known == (meta['session'], meta['tick']):
                return meta, None
            return meta, {cam: f.read(size) for cam, size in meta['sizes'].items()}
    except (OSError, ValueError, KeyError):
        return None


def publish(engine, filename):
    import av
    from fractions import Fraction
    codec = av.CodecContext.create('mjpeg', 'w')
    codec.width, codec.height = 1280, 720
    codec.pix_fmt, codec.time_base = 'yuvj420p', Fraction(1, 30)
    codec.thread_count = 2
    resize = av.video.reformatter.VideoReformatter()
    previous = -1
    temp = filename.with_suffix('.tmp')
    try:
        while not engine.done.wait(.09):
            with engine.lock:
                sample = engine.sample
            if not sample or sample[0] == previous:
                continue
            previous, mono, tokens, images = sample
            data = {}
            for cam, frame in images.items():
                small = resize.reformat(frame, width=1280, height=720, format='yuvj420p')
                small.pts, small.time_base, small.pict_type = None, Fraction(1, 30), 0
                data[cam] = bytes(codec.encode(small)[0])
            header = dict(session=engine.session, tick=previous, mono=mono, tokens=tokens,
                          sizes={c: len(b) for c, b in data.items()})
            with temp.open('wb') as f:
                f.write(json.dumps(header).encode()+b'\n')
                f.writelines(data.values())
            os.replace(temp, filename)
    finally:
        temp.unlink(missing_ok=True)
        filename.unlink(missing_ok=True)
