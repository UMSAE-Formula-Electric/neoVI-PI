"""Run from the repo root:  python3 -m unittest discover -s tests"""
import queue
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import vcan_mirror as vm  # noqa: E402


class FakeSock:
    def __init__(self, fail_with=None):
        self.sent, self.bound, self.closed, self.fail_with = [], None, False, fail_with

    def setblocking(self, flag):
        assert flag is False

    def bind(self, addr):
        self.bound = addr

    def send(self, raw):
        if self.fail_with:
            raise self.fail_with
        self.sent.append(raw)
        return len(raw)

    def close(self):
        self.closed = True


class PackTests(unittest.TestCase):
    def test_standard_id(self):
        raw = vm.pack_frame(0x123, b"\x01\x02", extended=False)
        self.assertEqual(len(raw), 16)
        self.assertEqual(vm.unpack_frame(raw), (0x123, b"\x01\x02", False, False))

    def test_extended_id_keeps_eff_flag(self):
        raw = vm.pack_frame(0x18F02A80, bytes(range(8)), extended=True)
        can_id = int.from_bytes(raw[:4], sys.byteorder)
        self.assertTrue(can_id & vm.CAN_EFF_FLAG)
        self.assertEqual(vm.unpack_frame(raw), (0x18F02A80, bytes(range(8)), True, False))

    def test_low_id_marked_extended_stays_extended(self):
        # J1939-style IDs can be numerically small; the flag, not the value, decides.
        self.assertEqual(vm.unpack_frame(vm.pack_frame(0x16, b"\x04", True))[2], True)

    def test_remote_frame(self):
        self.assertEqual(vm.unpack_frame(vm.pack_frame(0x7C0, b"", False, remote=True))[3], True)

    def test_rejects_fd_length(self):
        with self.assertRaises(ValueError):
            vm.pack_frame(1, bytes(9), False)


class MirrorTests(unittest.TestCase):
    def test_routes_by_key_and_shares_socket_per_iface(self):
        socks = []
        m = vm.VcanMirror({1: "vcan0", 2: "vcan1", 3: "vcan0"},
                          socket_factory=lambda: socks.append(FakeSock()) or socks[-1])
        self.assertEqual(len(socks), 2)
        m.send(1, 0x10, b"\xaa", False)
        m.send(2, 0x20, b"\xbb", False)
        m.send(3, 0x30, b"\xcc", False)
        self.assertFalse(m.send(99, 0x40, b"", False))  # unmapped: ignored, not dropped
        v0, v1 = socks
        self.assertEqual(v0.bound, ("vcan0",))
        self.assertEqual([vm.unpack_frame(r)[0] for r in v0.sent], [0x10, 0x30])
        self.assertEqual([vm.unpack_frame(r)[0] for r in v1.sent], [0x20])
        self.assertEqual((m.sent, m.dropped), (3, 0))
        m.close()
        self.assertTrue(v0.closed and v1.closed)

    def test_full_buffer_drops_and_counts_never_raises(self):
        m = vm.VcanMirror({1: "vcan0"}, socket_factory=lambda: FakeSock(BlockingIOError()))
        for _ in range(5):
            self.assertFalse(m.send(1, 0x10, b"", False))
        self.assertEqual((m.sent, m.dropped), (0, 5))
        self.assertIn("5 dropped", m.stats())

    def test_interface_down_drops(self):
        m = vm.VcanMirror({1: "vcan0"}, socket_factory=lambda: FakeSock(OSError(100, "Network is down")))
        m.send(1, 0x10, b"", False)
        self.assertEqual(m.errors, {"Network is down": 1})

    def test_bad_iface_fails_at_startup(self):
        class Bad(FakeSock):
            def bind(self, addr):
                raise OSError(19, "No such device")
        with self.assertRaises(OSError):
            vm.VcanMirror({1: "vcan9"}, socket_factory=Bad)

    def test_parse_mirror_args(self):
        self.assertEqual(vm.parse_mirror_args(["HSCAN=vcan0", "DW CAN 02=vcan1"]),
                         {"HSCAN": "vcan0", "DW CAN 02": "vcan1"})
        with self.assertRaises(ValueError):
            vm.parse_mirror_args(["HSCAN"])


try:
    import ics  # noqa: F401
    import new_logger as nl
except ImportError:  # python-ics / cantools not installed
    nl = None


@unittest.skipIf(nl is None, "python-ics and cantools needed")
class CaptureThreadTests(unittest.TestCase):
    def test_capture_mirrors_frames_with_flags_and_skips_error_frames(self):
        def msg(net, arb, data, status):
            m = ics.SpyMessage()
            m.NetworkID, m.ArbIDOrHeader, m.NumberBytesData = net, arb, len(data)
            m.Data, m.StatusBitField = tuple(data), status
            return m

        batch = [
            msg(ics.NETID_HSCAN, 0xA6, b"\x01\x02", 0),
            msg(ics.NETID_HSCAN2, 0x18F02A80, bytes(8), ics.SPY_STATUS_XTD_FRAME),
            msg(ics.NETID_HSCAN, 0x55, b"", ics.SPY_STATUS_GLOBAL_ERR),
            msg(ics.NETID_MSCAN, 0x99, b"", 0),  # not a selected channel
        ]
        stop = threading.Event()
        calls = []

        def fake_get_messages(dev):
            calls.append(1)
            if len(calls) > 1:
                stop.set()
                return [], 0
            return batch, 0

        socks = {}

        def factory():
            s = FakeSock()
            socks[len(socks)] = s
            return s

        mirror = vm.VcanMirror({ics.NETID_HSCAN: "vcan0", ics.NETID_HSCAN2: "vcan1"}, socket_factory=factory)
        orig = nl.ics.get_messages
        nl.ics.get_messages = fake_get_messages
        try:
            q = queue.Queue()
            nl.capture_thread(None, {ics.NETID_HSCAN, ics.NETID_HSCAN2}, q, stop, 0.0, [0], mirror)
        finally:
            nl.ics.get_messages = orig

        v0, v1 = socks[0], socks[1]
        self.assertEqual([vm.unpack_frame(r) for r in v0.sent], [(0xA6, b"\x01\x02", False, False)])
        self.assertEqual([vm.unpack_frame(r) for r in v1.sent], [(0x18F02A80, bytes(8), True, False)])
        # The logger still gets every selected frame (including the error frame).
        items = []
        while not q.empty():
            items.append(q.get())
        self.assertEqual(len(items), 4)  # 3 frames + the stop sentinel


if __name__ == "__main__":
    unittest.main()
