import subprocess
import unittest

import discovery


class FakeProcess:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


class DiscoveryTests(unittest.TestCase):
    def tearDown(self):
        discovery.stop()

    def test_announces_the_dashboard_port_and_stops(self):
        calls = []
        process = FakeProcess()

        def popen(args, **kwargs):
            calls.append(args)
            return process

        self.assertTrue(discovery.start(5000, popen=popen, which=lambda name: "/usr/bin/" + name))
        self.assertEqual(calls[0][0], "/usr/bin/avahi-publish-service")
        self.assertEqual(calls[0][2:4], ["_matchday._tcp", "5000"])
        self.assertTrue(discovery.running())
        discovery.stop()
        self.assertTrue(process.terminated)
        self.assertFalse(discovery.running())

    def test_missing_tool_or_failed_start_leaves_the_dashboard_running(self):
        self.assertFalse(discovery.start(5000, which=lambda name: None))

        def broken(args, **kwargs):
            raise OSError("no such file")

        self.assertFalse(discovery.start(5000, popen=broken, which=lambda name: name))
        self.assertFalse(discovery.running())

    def test_long_host_names_are_cut_to_what_avahi_accepts(self):
        self.assertLessEqual(len(discovery.command(5000, name="x" * 200)[1].encode()), 63)


if __name__ == "__main__":
    unittest.main()
