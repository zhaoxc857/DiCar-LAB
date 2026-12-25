"""Compile the actual reference adapter and pass its UART output to the desktop."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.bus import DataBus
from core.protocol import JsonLineProtocol


@unittest.skipUnless(shutil.which("gcc"), "GCC required for the STM32 host adapter")
class FirmwareHostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.exe = Path(work.name) / ("host.exe" if os.name == "nt" else "host")
        fw = ROOT / "firmware" / "stm32f103_line_car"
        host = fw / "host_test"
        subprocess.run(["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", f"-I{fw}", f"-I{host}",
                        str(host / "dctp_port_host_test.c"), str(fw / "dctp_port.c"), "-o", str(cls.exe)],
                       check=True, timeout=60)

    def test_existing_watchdog(self):
        result = subprocess.check_output([self.exe], timeout=10)
        self.assertIn(b"ALL PASS", result)

    def test_full_compact_and_legacy_uart_roundtrip(self):
        raw = subprocess.check_output([self.exe, "--frames"], timeout=10)
        lines = raw.splitlines()
        self.assertEqual(9, len(lines))
        legacy, hello, full, compact, *rest = map(json.loads, lines)
        self.assertIn("data", legacy)
        self.assertNotIn("ts", legacy)
        self.assertEqual("HELLO", hello["type"])
        self.assertEqual("stm32f103_line_car", hello["vehicle"])
        self.assertEqual([0, 60, 20], hello["parameters"]["base_pwm"])
        self.assertEqual((500, 0), (full["ts"], full["n"]))
        self.assertTrue(compact["compact"])
        self.assertEqual([750, 1000, 1250, 1500], [row["ts"] for row in rest[:4]])
        self.assertEqual([1, 2, 3, 4], [row["n"] for row in rest[:4]])
        self.assertIn("data", rest[-1], "a legacy client must recover after compact mode expires")
        self.assertLess(sum(len(line) + 1 for line in lines[4:8]), 480)
        bus = DataBus()
        rows = []
        bus.telemetry.connect(rows.append)
        protocol = JsonLineProtocol(bus)
        protocol.feed(raw)
        self.assertEqual(7, len(rows))
        for key, value in rows[0].items():
            self.assertEqual(value, rows[2][key])
        self.assertEqual((1, 0, 1, -301, 405), tuple(rows[2][k] for k in (
            "line_0", "line_1", "line_7", "left_count", "right_count")))
