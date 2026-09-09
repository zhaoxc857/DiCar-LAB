import math
import os
import sys
import time
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.metrics import DEFAULT_SCORE_WEIGHTS, response_metrics, score_speed_metrics


def first_order(final, tau=0.2, dt=0.01, duration_s=3.0, noise=0.0):
    samples = []
    n = int(duration_s / dt)
    for i in range(n):
        t = i * dt
        y = final * (1.0 - math.exp(-t / tau))
        if noise:
            y += noise * math.sin(i * 12.9898)
        samples.append({"t": t, "target": final, "actual": y})
    return samples


def second_order(final, zeta=0.3, wn=15.0, dt=0.01, duration_s=3.0):
    samples = []
    n = int(duration_s / dt)
    wd = wn * math.sqrt(1.0 - zeta * zeta)
    phi = math.atan(math.sqrt(1.0 - zeta * zeta) / zeta)
    for i in range(n):
        t = i * dt
        y = final * (1.0 - math.exp(-zeta * wn * t) / math.sqrt(1.0 - zeta * zeta) * math.sin(wd * t + phi))
        samples.append({"t": t, "target": final, "actual": y})
    return samples


class ResponseMetricsTests(unittest.TestCase):
    def test_first_order_no_overshoot(self):
        m = response_metrics(first_order(100.0, tau=0.2))
        self.assertEqual(m["target"], 100.0)
        self.assertEqual(m["samples"], 300)
        self.assertAlmostEqual(m["overshoot_pct"], 0.0, places=6)
        self.assertAlmostEqual(m["rise_time_s"], 0.2 * math.log(9.0), delta=0.02)
        self.assertAlmostEqual(m["settling_time_s"], 0.2 * math.log(20.0), delta=0.02)
        self.assertLess(m["steady_error"], 0.01)
        self.assertEqual(m["target_crossings"], 0)

    def test_second_order_overshoot_and_crossings(self):
        zeta = 0.3
        m = response_metrics(second_order(100.0, zeta=zeta))
        expected_os = 100.0 * math.exp(-math.pi * zeta / math.sqrt(1.0 - zeta * zeta))
        self.assertAlmostEqual(m["overshoot_pct"], expected_os, delta=1.5)
        self.assertGreater(m["target_crossings"], 2)
        self.assertGreater(m["peak_time_s"], 0.0)
        self.assertAlmostEqual(m["peak_time_s"], math.pi / (15.0 * math.sqrt(1.0 - zeta * zeta)), delta=0.02)
        self.assertLess(m["rise_time_s"], 0.2)
        self.assertIsNotNone(m["settling_time_s"])
        self.assertGreater(m["settling_time_s"], m["rise_time_s"])

    def test_noisy_response_uses_wide_steady_window(self):
        m = response_metrics(first_order(100.0, tau=0.05, noise=2.0))
        self.assertLess(m["steady_error"], 2.0)
        self.assertGreater(m["steady_error"], 0.5)

    def test_tiny_amplitude_reports_reason_instead_of_noise_overshoot(self):
        # 起点已在目标附近：超调/上升/整定完全由噪声决定，不能算成 100%~1e10%
        samples = [{"t": i * 0.01, "target": 500.0, "actual": 500.0 + 0.4 * math.sin(i * 12.9898)} for i in range(50)]
        m = response_metrics(samples)
        self.assertEqual(m["reason"], "阶跃幅值过小")
        self.assertNotIn("overshoot_pct", m)
        self.assertNotIn("rise_time_s", m)
        self.assertNotIn("settling_time_s", m)
        self.assertEqual(m["target"], 500.0)
        self.assertLess(m["steady_error"], 0.5)
        self.assertLess(m["rmse"], 0.5)
        # 评分不会因为噪声超调而爆炸
        self.assertLess(score_speed_metrics(m), 200.0)
        # 完全静止在目标上同样只给 reason
        flat = response_metrics([{"t": i * 0.01, "target": 100.0, "actual": 100.0} for i in range(50)])
        self.assertEqual(flat["reason"], "阶跃幅值过小")
        # 幅值略高于阈值（0.1% 目标）时仍正常计算
        ok = response_metrics(first_order(100.0, tau=0.2))
        self.assertNotIn("reason", ok)
        self.assertIn("overshoot_pct", ok)

    def test_settling_none_when_last_sample_out_of_band(self):
        samples = first_order(100.0, tau=0.1, duration_s=2.0)
        samples[-1]["actual"] = 80.0
        m = response_metrics(samples)
        self.assertIsNone(m["settling_time_s"])

    def test_settling_after_late_disturbance(self):
        samples = first_order(100.0, tau=0.05, duration_s=2.0)
        samples[150]["actual"] = 50.0
        m = response_metrics(samples)
        self.assertAlmostEqual(m["settling_time_s"], samples[151]["t"], places=9)

    def test_single_noise_spike_does_not_trigger_rise(self):
        samples = first_order(100.0, tau=0.3, duration_s=3.0)
        samples[3]["actual"] = 95.0
        m = response_metrics(samples)
        self.assertAlmostEqual(m["rise_time_s"], 0.3 * math.log(9.0), delta=0.03)

    def test_negative_step_direction(self):
        samples = [{"t": i * 0.01, "target": -100.0, "actual": -100.0 * (1 - math.exp(-i * 0.01 / 0.1))} for i in range(200)]
        m = response_metrics(samples)
        self.assertEqual(m["target"], -100.0)
        self.assertAlmostEqual(m["overshoot_pct"], 0.0, places=6)
        self.assertIsNotNone(m["rise_time_s"])

    def test_short_or_zero_target(self):
        self.assertEqual(response_metrics([{"t": 0, "target": 1, "actual": 1}] * 4), {})
        m = response_metrics([{"t": i, "target": 0.0, "actual": 1.0} for i in range(10)])
        self.assertEqual(set(m), {"rmse"})
        self.assertAlmostEqual(m["rmse"], 1.0)

    def test_custom_keys(self):
        samples = [{"ts": i * 0.01, "target_rpm": 500.0, "actual_rpm": 500.0 * (1 - math.exp(-i * 0.01 / 0.1))} for i in range(200)]
        m = response_metrics(samples, target_key="target_rpm", actual_key="actual_rpm", time_key="ts")
        self.assertEqual(m["target"], 500.0)
        self.assertAlmostEqual(m["rise_time_s"], 0.1 * math.log(9.0), delta=0.02)
        self.assertAlmostEqual(m["settling_time_s"], 0.1 * math.log(20.0), delta=0.02)

    def test_performance_3000_samples(self):
        samples = second_order(500.0, dt=0.001, duration_s=3.0)
        self.assertEqual(len(samples), 3000)
        response_metrics(samples)
        t0 = time.perf_counter()
        response_metrics(samples)
        self.assertLess(time.perf_counter() - t0, 0.05)


class ScoreTests(unittest.TestCase):
    def test_empty_metrics(self):
        self.assertEqual(score_speed_metrics({}), 1e9)
        self.assertEqual(score_speed_metrics(None), 1e9)

    def test_amplitude_invariance(self):
        big = score_speed_metrics(response_metrics(second_order(500.0, dt=0.01)))
        small = score_speed_metrics(response_metrics(second_order(50.0, dt=0.01)))
        self.assertLess(abs(big - small) / max(big, small), 0.05)

    def test_weights_override(self):
        m = {"target": 100.0, "rmse": 10.0, "steady_error": 0.0, "overshoot_pct": 0.0,
             "rise_time_s": 0.0, "settling_time_s": 0.0, "target_crossings": 0}
        self.assertAlmostEqual(score_speed_metrics(m), 10.0 * DEFAULT_SCORE_WEIGHTS["rmse_pct"])
        self.assertAlmostEqual(score_speed_metrics(m, {"rmse_pct": 2.0}), 20.0)
        self.assertEqual(DEFAULT_SCORE_WEIGHTS["rmse_pct"], 1.0)

    def test_none_penalties_and_absolute_fallback(self):
        m = {"rmse": 5.0, "steady_error": 1.0}
        expected = 5.0 * 1.0 + 1.0 * 1.2 + 3.0 * 20.0 + 4.0 * 12.0
        self.assertAlmostEqual(score_speed_metrics(m), expected)


if __name__ == "__main__":
    unittest.main()
