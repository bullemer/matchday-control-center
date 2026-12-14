"""Reader pause/resume (needs the AI environment: ai-venv/bin/python tests/worker_reader_pause.py)."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai_director_worker as w


class Fake(w.Reader):
    starts = 0

    def command(self, hw):
        Fake.starts += 1
        return ["cat", "/dev/zero"]   # endless black frames


def wait(condition, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


reader = Fake("cam1", "unused", 5, False)
reader.start()
assert wait(lambda: reader.latest()[2]), "no frames"
first = reader.proc
reader.pause()
assert wait(lambda: first.poll() is not None), "decoder still running while paused"
assert wait(lambda: reader.latest() [0] is None and not reader.latest()[2]), "old frame kept"
time.sleep(1.2)
assert Fake.starts == 1, "decoder restarted while paused"
assert reader.error == "", reader.error
reader.resume()
assert wait(lambda: reader.latest()[2]), "no frames after resume"
assert Fake.starts == 2
reader.stop()
reader.join(3)
assert not reader.is_alive() and reader.proc.poll() is not None
print("reader pause/resume OK")
