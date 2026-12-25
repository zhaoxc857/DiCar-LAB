"""Exercise actual page wiring without opening any hardware."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "CAR_LAB"))

from PySide6.QtWidgets import QApplication
from core.bus import DataBus
from core.config import load_vehicle_config
from core.protocol import JsonLineProtocol
from core.transport import TransportManager
from ui.main_window import MainWindow


class DesktopSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_simulated_run_and_can_selector_use_isolated_settings(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, DICAR_SMOKE_TEST="1", DICAR_TEST_DATA=tmp):
            config = load_vehicle_config()
            bus = DataBus()
            link = TransportManager(bus, JsonLineProtocol(bus), config)
            win = MainWindow(bus, link, config)
            try:
                self.assertTrue(Path(win.settings.fileName()).is_relative_to(tmp))
                pages = {name: win.stack.widget(i) for i, (name, _, _) in enumerate(win.page_specs)}
                for label in ("仿真闯关", "AI 调参", "固件烧录"):
                    self.assertTrue(Path(pages[label].settings.fileName()).is_relative_to(tmp))
                win.mode.setCurrentText("CAN")
                self.assertFalse(win.can_rate.isHidden())
                self.assertEqual(500000, win.can_rate.currentData())
                win.mode.setCurrentText("仿真")
                self.assertTrue(win.can_rate.isHidden())
                win.connect_btn.click()
                link.sim_timer.stop()
                scope = pages["示波器"]
                for _ in range(5):
                    link._sim_tick()
                scope._draw()
                self.assertAlmostEqual(0.08, scope.t[4] - scope.t[0], places=5)
                pages["系统诊断"]._update()
                self.assertIn("1.4", pages["系统诊断"].device.text())
                win.disconnect_btn.click()
                self.assertFalse(link.connected)
                self.assertTrue(win.connect_btn.isEnabled())
            finally:
                win.close()
                link.shutdown()
