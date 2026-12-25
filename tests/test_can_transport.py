"""Exercise the desktop CAN path with an in-memory SLCAN adapter."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "CAR_LAB"))

from PySide6.QtWidgets import QApplication

from core import slcan
from core.bus import DataBus
from core.config import validate_vehicle_config
from core.protocol import JsonLineProtocol
from core.transport import TransportManager


class CanCodecTests(unittest.TestCase):
    def test_full_classic_frame_and_limits(self):
        frame = slcan.CanFrame(0x621, bytes(range(8)))
        self.assertEqual(frame, slcan.parse_line("t62180001020304050607\r"))
        self.assertIsNone(slcan.parse_line("tABC0"))
        self.assertIsNone(slcan.parse_line("T200000000"))
        for bad in (slcan.CanFrame(0x800), slcan.CanFrame(1, b"123456789")):
            with self.assertRaises(ValueError):
                slcan.encode_frame(bad)

    def test_little_endian_header_and_data_fragment(self):
        frames = slcan.fragment(b"1234567\n", 3, 0x620)
        self.assertEqual([b"\x30\x08\x00", b"\x311234567", b"\x32\n"], [f.data for f in frames])
        with self.assertRaises(ValueError):
            slcan.fragment(b"a" * 1024 + b"\n", 0, 0x620)

    def test_reassembly_rejects_gaps_and_ignores_other_ids(self):
        rx = slcan.Reassembler(0x621)
        body = ('{"type":"NOTE","data":"' + '测试' * 48 + '"}\n').encode()
        frames = slcan.fragment(body, 15, 0x621)
        self.assertEqual(b"\xf0" + len(body).to_bytes(2, "little") + b"\x69\x00", frames[16].data)
        for missing in (2, 16, 17):
            results = [rx.feed(f) for i, f in enumerate(frames) if i != missing]
            self.assertFalse(any(results))
        for f in frames[:-1]:
            self.assertIsNone(rx.feed(f))
            self.assertIsNone(rx.feed(slcan.CanFrame(0x620, b"\x31a")))
        self.assertEqual(body, rx.feed(frames[-1]))
        self.assertIsNone(rx.feed(frames[-1]))

    def test_can_vehicle_defaults_and_bitrate_validation(self):
        cfg = {"vehicle": {"id": "can"}, "transport": {"type": "can", "bitrate": 500000}}
        self.assertEqual([], validate_vehicle_config(cfg))
        cfg["transport"]["bitrate"] = 1111
        self.assertTrue(any("bitrate" in item["message"] for item in validate_vehicle_config(cfg)))


    @unittest.skipUnless(shutil.which("gcc"), "GCC required for the CAN bridge")
    def test_portable_bridge_matches_desktop_across_blocks(self):
        fw = Path(__file__).resolve().parents[1] / "firmware" / "can_bridge"
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / ("bridge.exe" if os.name == "nt" else "bridge")
            subprocess.run(["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", str(fw / "dctp_can.c"),
                            str(fw / "host_test" / "bridge.c"), "-o", str(exe)], check=True, timeout=60)
            for size in (7, 105, 106, 324, 1024):
                msg = b"x" * (size - 1) + b"\n"
                frames = [f.data.hex() for f in slcan.fragment(msg, 11, 0x620)]
                payload = "\n".join(frames[:1] + frames[2:] + frames) + "\n"
                out = subprocess.check_output([exe], input=payload, text=True, timeout=10)
                # The C bridge responds with seq 13. The damaged first transfer must be discarded.
                self.assertEqual([f.data.hex() for f in slcan.fragment(msg, 13, 0x621)], out.splitlines())


class Adapter:
    def __init__(self, *args, **kwargs):
        self.rx = bytearray()
        self.writes = []
        self.closed = False

    def close(self):
        self.closed = True

    @property
    def in_waiting(self):
        return len(self.rx)

    def read(self, n):
        data = bytes(self.rx[:n])
        del self.rx[:n]
        return data

    def write(self, data):
        self.writes.append(data)
        return len(data)


class CanTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.bus = DataBus()
        self.link = TransportManager(self.bus, JsonLineProtocol(self.bus), {})
        self.adapter = Adapter()
        serial = patch("core.transport.serial.Serial", return_value=self.adapter)
        serial.start()
        self.addCleanup(serial.stop)
        self.addCleanup(self.link.shutdown)

    def until(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertTrue(predicate())

    def open(self):
        self.link.connect_can("VIRTUAL", 500000)
        for i, expected in enumerate((b"C\r", b"S6\r", b"O\r")):
            self.until(lambda i=i: len(self.adapter.writes) > i)
            self.assertFalse(self.link.connected)
            self.assertEqual(expected, self.adapter.writes[i])
            self.adapter.rx.extend(b"\r")

    def read_request(self, i):
        self.until(lambda: len(self.adapter.writes) > i)
        rx = slcan.Reassembler(0x620)
        for line in self.adapter.writes[i].decode().splitlines():
            result = rx.feed(slcan.parse_line(line))
            if result:
                return json.loads(result)
        self.fail("incomplete CAN request")

    def reply(self, payload):
        raw = (json.dumps(payload) + "\n").encode()
        for f in slcan.fragment(raw, 4, 0x621):
            self.adapter.rx.extend(slcan.encode_frame(f).encode() + b"\r")

    def test_adapter_ack_get_and_telemetry_end_to_end(self):
        rows = []
        self.bus.telemetry.connect(rows.append)
        self.open()
        self.until(lambda: self.link.connected)
        self.assertEqual("HELLO", self.read_request(3)["type"])
        self.link.get_param("line_kp")
        get = self.read_request(4)
        self.assertEqual("GET", get["type"])
        self.reply({"type": "ACK", "key": "line_kp", "seq": get["seq"], "value": 4, "ok": True})
        self.reply({"type": "TEL", "ts": 20, "n": 1, "data": {"line_error": -0.5}})
        self.until(lambda: len(rows) == 1)
        self.assertEqual([{"line_error": -0.5}], rows)
        self.assertEqual(4, self.link.param_cache["line_kp"])
        self.link.disconnect()
        self.until(lambda: self.adapter.closed)
        self.assertEqual(b"C\r", self.adapter.writes[-1])

    def test_adapter_reject_prevents_false_connection(self):
        self.link.connect_can("VIRTUAL", 250000)
        self.until(lambda: self.adapter.writes)
        self.adapter.rx.extend(b"\r")
        self.until(lambda: len(self.adapter.writes) == 2)
        self.adapter.rx.extend(b"\x07")
        self.until(lambda: self.adapter.closed)
        self.assertFalse(self.link.connected)
        self.assertIsNone(self.link.kind)
        self.assertNotIn(b"O\r", self.adapter.writes)

    def test_open_timeout_and_late_reply_after_switch_cannot_affect_another_session(self):
        self.link.connect_can("VIRTUAL", 500000)
        self.until(lambda: self.adapter.writes)
        generation = self.link._serial_generation
        self.link._can.deadline = time.monotonic() - 0.01
        self.link._poll()
        self.assertIsNone(self.link.kind)
        self.link.connect_sim()
        self.link._on_serial_opened(False, "late failure", generation)
        self.link._on_serial_rx(b"\r", generation)
        self.assertTrue(self.link.connected)
        self.assertEqual("sim", self.link.kind)
