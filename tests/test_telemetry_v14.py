import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import yaml
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "CAR_LAB"))

from PySide6.QtWidgets import QApplication, QFileDialog, QPushButton

from core.bus import DataBus
from core.config import list_vehicle_files, load_vehicle_config, validate_vehicle_config
from core.protocol import JsonLineProtocol
from core.session_recorder import SessionRecorder, load_recording
from core.transport import TransportManager
from ui.diagnostics import DiagnosticsPage
from ui.scope import ScopePage


class TelemetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.bus = DataBus()
        self.protocol = JsonLineProtocol(self.bus)
        self.received = []
        self.bus.telemetry.connect(self.received.append)

    def send(self, **fields):
        self.protocol.feed((json.dumps({"type": "TEL", **fields}) + "\n").encode())

    def test_device_time_survives_sparse_channels_wrap_and_batched_delivery(self):
        page = ScopePage(self.bus, {})
        self.addCleanup(page.close)
        self.send(ts=4294967286, n=4294967295, data={"rpm": 4})
        self.send(ts=10, n=0, data={"current": 2})
        self.send(ts=30, n=1, data={"rpm": 8})
        self.assertEqual([{"rpm": 4}, {"current": 2}, {"rpm": 8}], self.received)
        x, y = page._times_values("rpm")
        self.assertEqual([4, 8], y)
        self.assertAlmostEqual(0.040, x[1] - x[0], places=5)
        self.assertAlmostEqual(x[0] + 0.020, page._times_values("current")[0][0], places=5)
        self.assertEqual([4, None, 8], page._export_source()[1]["rpm"])
        self.assertEqual(0, self.protocol.clock.lost)

    def test_duplicate_and_late_frames_do_not_move_live_values_backwards(self):
        for n in (23, 26, 26, 25, 27):
            self.send(ts=n * 20, n=n, data={"rpm": n})
        self.assertEqual([23, 26, 27], [row["rpm"] for row in self.received])
        clock = self.protocol.clock
        self.assertEqual((2, 1, 1), (clock.lost, clock.duplicates, clock.late))
        self.assertAlmostEqual(0.4, clock.loss_ratio)

    def test_reboot_reanchors_and_legacy_or_invalid_metadata_uses_pc_time(self):
        with patch("time.monotonic", return_value=100.0) as now:
            page = ScopePage(self.bus, {})
            self.addCleanup(page.close)
            self.send(ts=85000, n=300, data={"x": 1})
            now.return_value = 101.0
            self.send(ts=5, n=0, data={"x": 2})
            self.send(ts=45, n=1, data={"x": 3})
            now.return_value = 102.0
            self.send(ts=True, n="2", data={"x": 4})
            now.return_value = 103.0
            self.send(data={"x": 5})
            self.assertEqual([0, 1, 1.04, 2, 3], [round(t, 3) for t in page.t])
            self.assertEqual(0, self.protocol.clock.lost)
            self.assertEqual("PC", self.protocol.clock.source)

    def test_recording_uses_sample_intervals(self):
        recorder = SessionRecorder(self.bus)
        with tempfile.TemporaryDirectory() as tmp, patch("core.session_recorder.recordings_dir", return_value=Path(tmp)):
            recorder.start()
            try:
                self.send(ts=50, n=1, data={"x": 1})
                self.send(ts=250, n=2, data={"x": 2})
            finally:
                path = recorder.stop()
            rows = load_recording(path)
            self.assertAlmostEqual(0.2, rows[1][0] - rows[0][0], places=4)

    def test_compact_frame_expands_line_sensor_bitmap_and_rejects_bad_samples(self):
        self.send(ts=0, n=0, line1=[0.5, 129, 12, 15, 22, 23, 122, 148])
        self.send(ts=5, n=1, line1=[1, 2])
        self.send(ts=5, n=1, line1=[0, 256, 1, 2, 3, 4, 5, 6])
        self.send(ts=5, n=1, line1=[0, 1, 1, 2, None, 4, 5, 6])
        self.assertEqual(1, len(self.received))
        d = self.received[0]
        self.assertEqual([1, 0, 0, 0, 0, 0, 0, 1], [d[f"line_{i}"] for i in range(8)])
        self.assertEqual((0.5, 129, 12, 15, 22, 23, 122, 148),
                         tuple(d[k] for k in ("line_error", "line_bits", "left_cps", "right_cps",
                                              "left_pwm", "right_pwm", "left_count", "right_count")))

    def test_draft_exports_only_valid_device_metadata_and_defaults_to_simulation(self):
        link = TransportManager(self.bus, self.protocol, {})
        self.addCleanup(link.shutdown)
        page = DiagnosticsPage(self.bus, link, {"vehicle": {"id": "unknown"}})
        self.addCleanup(page.close)
        buttons = {b.text(): b for b in page.findChildren(QPushButton)}
        self.assertIn("导出车型草稿", buttons)
        export = buttons["导出车型草稿"]
        self.assertFalse(export.isEnabled())
        link.connect_sim()
        hello = {"type": "HELLO", "version": "1.4", "vehicle": "demo", "parameters": {
            "line_kp": [0, 20, 4], "line_kd": {"label": "D", "default": 2}},
            "transport": {"type": "serial", "port": "COM99"}}
        self.protocol.feed((json.dumps(hello) + "\n").encode())
        self.assertTrue(export.isEnabled())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.yaml"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                export.click()
            cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertEqual([], validate_vehicle_config(cfg))
        self.assertEqual({"type": "sim"}, cfg["transport"])
        self.assertEqual("demo", cfg["vehicle"]["id"])
        by_key = {p["key"]: p for p in cfg["parameters"]}
        self.assertEqual((0, 20, 4), tuple(by_key["line_kp"][k] for k in ("min", "max", "default")))
        self.assertEqual("D", by_key["line_kd"]["label"])
        self.assertEqual({}, link.param_cache)
        for invalid in ({"vehicle": "../outside"}, {"parameters": {"x": [0, 2, 5]}}):
            self.protocol.feed((json.dumps(hello | invalid) + "\n").encode())
            self.assertFalse(export.isEnabled())
        link.disconnect()
        self.assertFalse(export.isEnabled())

    def test_9600_serial_requests_compact_and_renews_only_after_confirmation(self):
        link = TransportManager(self.bus, self.protocol, {})
        self.addCleanup(link.shutdown)
        tx = []
        self.bus.tx_text.connect(lambda raw: tx.append(json.loads(raw)))
        link.kind = "serial"
        link._serial_meta = ("串口", "TEST", 9600)
        with patch("time.monotonic", return_value=4) as now:
            link._on_serial_opened(True, "TEST", link._serial_generation)
            self.assertEqual([{"type": "HELLO", "version": "1.4", "compact": True}], tx)
            now.return_value = 10
            link._poll()
            self.assertEqual(1, len(tx))
            self.protocol.feed(b'{"type":"HELLO","version":"1.4","compact":true}\n')
            link._poll()
            link._poll()
            self.assertEqual([tx[0], tx[0]], tx)
            self.assertEqual(2, len(tx))

    def test_sim_profiles_match_announced_and_readable_defaults(self):
        for path in list_vehicle_files():
            cfg = load_vehicle_config(path)
            if cfg.get("transport", {}).get("type") != "sim":
                continue
            with self.subTest(path=path.name):
                self.assertEqual([], validate_vehicle_config(cfg))
                bus = DataBus()
                link = TransportManager(bus, JsonLineProtocol(bus), cfg)
                try:
                    link.connect_sim()
                    specs = link.protocol.hello["parameters"]
                    for parameter in cfg["parameters"]:
                        key = parameter["key"]
                        self.assertEqual(parameter["default"], specs[key]["default"], key)
                        link.get_param(key)
                        self.assertEqual(parameter["default"], link.param_cache[key], key)
                finally:
                    link.shutdown()

    def test_connect_sim_handshake_diagnostics_and_reconnect_clear_old_session(self):
        config = {"vehicle": {"id": "test_sim"}}
        link = TransportManager(self.bus, self.protocol, config)
        self.addCleanup(link.shutdown)
        page = DiagnosticsPage(self.bus, link, config)
        self.addCleanup(page.close)
        frames = []
        self.bus.rx_text.connect(lambda raw: frames.append(json.loads(raw)))
        link.connect_sim()
        link._sim_tick()
        link._sim_tick()
        self.assertEqual("HELLO", frames[0]["type"])
        self.assertEqual("1.4", frames[0]["version"])
        self.assertIn("speed_kp", frames[0]["parameters"])
        self.assertEqual([(20, 0), (40, 1)], [(f["ts"], f["n"]) for f in frames[1:]])
        page._update()
        self.assertIn("50.0 Hz", page.rate.text())
        self.send(ts=80, n=3, data={"speed": 1})
        page._update()
        self.assertIn("test_sim", page.device.text())
        self.assertIn("25.0%", page.quality.text())
        self.protocol.feed(b'{"type":"TEL","data":')
        link.disconnect()
        self.assertFalse(self.protocol.buffer)
        self.assertFalse(self.protocol.hello)
        self.assertEqual(0, self.protocol.clock.lost)
        link.connect_sim()
        link._sim_tick()
        self.assertEqual(0, frames[-1]["n"])
