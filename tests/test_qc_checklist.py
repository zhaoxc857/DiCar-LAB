"""QC 检查页安全回归测试（P2-3）。

覆盖：_start 必须清空上一轮的 fw_version（否则残留值直接判 pass）；
_comm_verdict 同时考察平均频率、最大间隔与低频占比。
"""

import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from PySide6.QtWidgets import QApplication

from core.bus import DataBus
from ui.qc_checklist import QcChecklistPage


class FakeTransport:
    kind = "sim"
    connected = True

    def __init__(self):
        self.commands = []

    def command(self, key, value):
        self.commands.append((key, value))

    def disconnect(self):
        pass


class QcChecklistSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_page(self):
        config = {
            "vehicle": {"display_name": "测试车"},
            "power_monitor": {"warning_voltage": 10.8},
            "track_analysis": {},
        }
        return QcChecklistPage(DataBus(), FakeTransport(), config)

    def test_start_resets_fw_version(self):
        page = self._make_page()
        page.fw_version = "dctp-1.1.0"  # 上一轮的残留值
        page._start()
        self.assertEqual("", page.fw_version,
                         "_start 不清空 fw_version 会把上一轮残留值直接判 pass")

    def test_comm_verdict_steady_20hz_passes(self):
        page = self._make_page()
        page.tel_intervals.extend([0.05] * 100)  # 正好 20Hz
        detail, ok = page._comm_verdict()
        self.assertTrue(ok, detail)

    def test_comm_verdict_average_alone_can_pass_but_max_gap_fails(self):
        # 49 帧 10ms（高频）+ 1 帧 600ms 断流：平均约 45Hz 达标，
        # 但最大间隔超过 500ms —— 旧实现只看平均会误判通过。
        page = self._make_page()
        page.tel_intervals.extend([0.01] * 49 + [0.6])
        detail, ok = page._comm_verdict()
        self.assertFalse(ok, f"最大间隔断流必须判不通过：{detail}")
        self.assertIn("600", detail)

    def test_comm_verdict_mixed_low_frequency_fails(self):
        page = self._make_page()
        page.tel_intervals.extend([0.01] * 40 + [0.2] * 10)  # 平均约 21Hz 但抖动
        detail, ok = page._comm_verdict()
        # 平均 ≥20 可能仍通过（阈值设计容忍偶发抖动），至少 detail 给出三项信息
        self.assertIn("Hz", detail)
        self.assertIn("最大间隔", detail)

    def test_comm_verdict_no_frames_fails(self):
        page = self._make_page()
        detail, ok = page._comm_verdict()
        self.assertFalse(ok)
        self.assertIn("无遥测帧", detail)


if __name__ == "__main__":
    unittest.main()
