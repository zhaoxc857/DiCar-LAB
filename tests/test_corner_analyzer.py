import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.corner_analyzer import CornerAnalyzer


def feed(analyzer, values, key="gyro_z", dt=0.05, start=0.0, extra=None):
    """按固定步长喂入一列指标值，返回所有事件。"""
    out = []
    for i, v in enumerate(values):
        data = {key: v, "speed": 1.0}
        if extra:
            data.update(extra)
        out.extend(analyzer.update(data, start + i * dt))
    return out


class CornerAnalyzerTests(unittest.TestCase):
    def test_yaw_rate_enter_exit_with_debounce(self):
        ca = CornerAnalyzer({"enter_hold_ms": 100, "exit_hold_ms": 150})
        events = feed(ca, [30.0, 30.0, 30.0, 30.0, 30.0, 30.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        types = [e["type"] for e in events]
        self.assertEqual(types, ["enter", "exit"])
        self.assertAlmostEqual(events[0]["corner"]["enter_time"], 0.0)
        self.assertAlmostEqual(events[1]["corner"]["exit_time"], 0.30)
        self.assertAlmostEqual(events[1]["corner"]["duration"], 0.30)
        self.assertEqual(ca.state, "STRAIGHT")

    def test_short_spike_below_hold_does_not_enter(self):
        ca = CornerAnalyzer({"enter_hold_ms": 200})
        events = feed(ca, [30.0, 30.0, 0.0, 0.0, 30.0, 0.0, 0.0])
        self.assertEqual(events, [])
        self.assertEqual(ca.counts()["enter"], 0)
        self.assertIsNone(ca.active_corner())

    def test_direction_and_direction_sign(self):
        ca = CornerAnalyzer({"enter_hold_ms": 0})
        left = feed(ca, [30.0])
        self.assertEqual(left[0]["corner"]["direction"], "左弯")
        ca.reset()
        right = feed(ca, [-30.0])
        self.assertEqual(right[0]["corner"]["direction"], "右弯")
        flipped = CornerAnalyzer({"enter_hold_ms": 0, "direction_sign": -1})
        ev = feed(flipped, [30.0])
        self.assertEqual(ev[0]["corner"]["direction"], "右弯")

    def test_s_bend_reversal_finishes_and_starts(self):
        ca = CornerAnalyzer({"enter_hold_ms": 0, "direction_change_hold_ms": 100, "exit_hold_ms": 1000})
        events = feed(ca, [30.0, 30.0, 30.0, -30.0, -30.0, -30.0, -30.0])
        types = [e["type"] for e in events]
        self.assertEqual(types, ["enter", "exit", "enter"])
        self.assertEqual(events[0]["corner"]["direction"], "左弯")
        self.assertEqual(events[2]["corner"]["direction"], "右弯")
        self.assertAlmostEqual(events[1]["corner"]["exit_time"], events[2]["corner"]["enter_time"])
        self.assertEqual(ca.active_corner()["direction"], "右弯")
        self.assertEqual(ca.counts(), {"enter": 2, "exit": 1, "left": 1, "right": 1, "completed": 1})

    def test_curvature_source_and_auto_selection(self):
        cur = CornerAnalyzer({"source": "curvature", "enter_hold_ms": 0})
        self.assertTrue(feed(cur, [0.2], key="curvature", extra={"gyro_z": 0.0}))
        cur.reset()
        self.assertEqual(feed(cur, [0.0, 0.0], key="curvature", extra={"gyro_z": 30.0}), [])

        auto = CornerAnalyzer({"source": "auto", "enter_hold_ms": 0})
        self.assertEqual(feed(auto, [0.0], key="curvature", extra={"gyro_z": 30.0}), [])
        auto.reset()
        ev = feed(auto, [30.0])
        self.assertEqual(ev[0]["type"], "enter")
        auto.reset()
        self.assertEqual(auto.update({"curvature": "bad"}, 0.0), [])

    def test_counts_and_active_corner_tracking(self):
        ca = CornerAnalyzer({"enter_hold_ms": 0, "exit_hold_ms": 0})
        ca.update({"gyro_z": 20.0, "speed": 2.0, "tracking_error": 0.1}, 0.0)
        active = ca.active_corner()
        self.assertEqual(active["enter_speed"], 2.0)
        ca.update({"gyro_z": 40.0, "speed": 1.0, "tracking_error": -0.5}, 0.1)
        active = ca.active_corner()
        self.assertEqual(active["min_speed"], 1.0)
        self.assertEqual(active["peak_yaw_rate"], 40.0)
        self.assertEqual(active["max_error"], 0.5)
        ca.update({"gyro_z": 0.0, "speed": 3.0}, 0.2)
        self.assertIsNone(ca.active_corner())
        self.assertEqual(ca.counts()["completed"], 1)
        self.assertEqual(ca.events[0].exit_speed, 3.0)


if __name__ == "__main__":
    unittest.main()
