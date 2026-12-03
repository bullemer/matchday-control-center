import time
import unittest

from test_control import m


class ProcessTests(unittest.TestCase):
    def test_a_media_process_keeps_its_own_last_error_line_and_exit_code(self):
        # The wrapper around every media process must end without output of its own: its
        # interpreter's shutdown error ("<no Python frame>") replaced ffmpeg's last line.
        proc = m.Process(["sh", "-c", "echo 'real error' >&2; exit 3"])
        deadline = time.monotonic() + 10
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        while proc.error == "" and time.monotonic() < deadline:  # the reader thread
            time.sleep(0.02)
        time.sleep(0.1)
        self.assertEqual(proc.poll(), 3)
        self.assertEqual(proc.error, "real error")


if __name__ == "__main__":
    unittest.main()
