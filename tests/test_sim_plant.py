import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.metrics import response_metrics
from core.sim_plant import (
    CustomLoop,
    HeadingLoop,
    MotorPlant,
    PidController,
    SpeedLoop,
    simulate_step,
)


def speed_metrics(kp, ki, kd, duration=4.0):
    gains = {"speed_kp": kp, "speed_ki": ki, "speed_kd": kd}
    return response_metrics(simulate_step(lambda dt: SpeedLoop(None, dt), gains, 500.0, duration))


def heading_metrics(kp, ki, kd, duration=5.0):
    gains = {
        "heading_kp": kp, "heading_ki": ki, "heading_kd": kd,
        "yaw_rate_kp": 0.85, "yaw_rate_ki": 0.06, "yaw_rate_kd": 0.01,
    }
    return response_metrics(simulate_step(lambda dt: HeadingLoop(None, dt), gains, 90.0, duration))


class PidControllerTests(unittest.TestCase):
    def test_anti_windup_freezes_integral_when_saturated(self):
        pid = PidController(1.0, 1.0, 0.0, -10.0, 10.0, 0.1)
        for _ in range(50):
            pid.update(100.0, 0.0)
        self.assertLessEqual(pid.integral, 10.0 + 1e-9)
        self.assertEqual(10.0, pid.output)

    def test_derivative_on_measurement_has_no_setpoint_kick(self):
        pid = PidController(0.0, 0.0, 1.0, -100.0, 100.0, 0.02)
        pid.update(0.0, 0.0)
        self.assertEqual(0.0, pid.update(500.0, 0.0))
        self.assertLess(pid.update(500.0, 10.0), 0.0)

    def test_reset_clears_state(self):
        pid = PidController(1.0, 1.0, 1.0, -100.0, 100.0, 0.02)
        for _ in range(10):
            pid.update(10.0, 1.0)
        pid.reset()
        self.assertEqual(0.0, pid.integral)
        self.assertIsNone(pid.prev_measured)


class MotorPlantTests(unittest.TestCase):
    def test_deadzone_and_delay(self):
        plant = MotorPlant({"ripple_rpm": 0.0})
        for _ in range(100):
            plant.step(1.5)
        self.assertEqual(0.0, plant.true_rpm)
        plant = MotorPlant({"ripple_rpm": 0.0})
        for _ in range(plant.cfg["delay_steps"]):
            self.assertEqual(0.0, plant.step(50.0))
        self.assertGreater(plant.step(50.0), 0.0)

    def test_steady_state_gain_and_quantization(self):
        plant = MotorPlant({"ripple_rpm": 0.0})
        for _ in range(2000):
            y = plant.step(30.0)
        expected = (30.0 - plant.cfg["deadzone_pct"]) * plant.cfg["gain_rpm_per_pct"]
        self.assertAlmostEqual(expected, plant.true_rpm, delta=1.0)
        self.assertAlmostEqual(y / plant.quant_rpm, round(y / plant.quant_rpm), places=6)

    def test_deterministic(self):
        a = simulate_step(lambda dt: SpeedLoop(None, dt), {"speed_kp": 0.85, "speed_ki": 0.1, "speed_kd": 0.01}, 500.0, 2.0)
        b = simulate_step(lambda dt: SpeedLoop(None, dt), {"speed_kp": 0.85, "speed_ki": 0.1, "speed_kd": 0.01}, 500.0, 2.0)
        self.assertEqual(a, b)


class SpeedLoopCalibrationTests(unittest.TestCase):
    def test_default_gains(self):
        m = speed_metrics(0.85, 0.10, 0.01)
        self.assertLess(m["overshoot_pct"], 10.0)
        self.assertLess(m["rise_time_s"], 0.8)
        self.assertIsNotNone(m["settling_time_s"])
        self.assertLess(m["settling_time_s"], 4.0)

    def test_mission1_initial_overshoots(self):
        m = speed_metrics(1.6, 0.12, 0.0)
        self.assertGreaterEqual(m["overshoot_pct"], 18.0)

    def test_mission2_initial_is_slow(self):
        m = speed_metrics(0.35, 0.05, 0.0)
        self.assertGreaterEqual(m["rise_time_s"], 1.0)

    def test_reference_solutions(self):
        m1 = speed_metrics(0.7, 0.10, 0.02)
        self.assertLessEqual(m1["overshoot_pct"], 10.0)
        self.assertLessEqual(m1["steady_error"], 2.0)
        m2 = speed_metrics(1.1, 0.10, 0.03)
        self.assertLessEqual(m2["rise_time_s"], 0.6)
        self.assertLessEqual(m2["overshoot_pct"], 20.0)

    def test_ki_removes_steady_error(self):
        self.assertGreater(speed_metrics(0.85, 0.0, 0.01)["steady_error"], 3.0)
        self.assertLess(speed_metrics(0.85, 0.10, 0.01)["steady_error"], 3.0)

    def test_kd_reduces_overshoot(self):
        self.assertLess(speed_metrics(1.6, 0.12, 0.05)["overshoot_pct"], speed_metrics(1.6, 0.12, 0.0)["overshoot_pct"])

    def test_large_kp_oscillates(self):
        self.assertGreaterEqual(speed_metrics(5.0, 0.10, 0.0)["target_crossings"], 3)


class HeadingLoopCalibrationTests(unittest.TestCase):
    GAINS = {
        "heading_kp": 2.4, "heading_ki": 0.0, "heading_kd": 0.12,
        "yaw_rate_kp": 0.85, "yaw_rate_ki": 0.06, "yaw_rate_kd": 0.01,
    }

    def test_mission3_initial_fails(self):
        m = heading_metrics(0.8, 0.0, 0.05)
        slow = m["settling_time_s"] is None or m["settling_time_s"] > 2.5
        self.assertTrue(slow or m["steady_error"] > 5.0)

    def test_mission3_reference_passes(self):
        m = heading_metrics(2.4, 0.0, 0.12)
        self.assertIsNotNone(m["settling_time_s"])
        self.assertLessEqual(m["settling_time_s"], 2.0)
        self.assertLessEqual(m["steady_error"], 3.0)

    def test_crossing_180_has_no_derivative_kick(self):
        """170° → −170°（最短路径 20°）穿越 ±180° 时外环 D 项不得产生饱和尖峰。"""
        loop = HeadingLoop(None, 0.02)
        for _ in range(400):
            loop.step(170.0, self.GAINS, 0.02)
        self.assertAlmostEqual(170.0, loop.yaw, delta=1.0)
        max_rate = max_steer = max_gyro = 0.0
        wrapped = False
        for _ in range(150):
            r = loop.step(-170.0, self.GAINS, 0.02)
            wrapped = wrapped or r["yaw"] < 0.0
            max_rate = max(max_rate, abs(r["target_yaw_rate"]))
            max_steer = max(max_steer, abs(r["steering_output"]))
            max_gyro = max(max_gyro, abs(r["gyro_z"]))
        self.assertTrue(wrapped, "航向应已穿越 ±180°")
        self.assertLess(max_rate, 120.0, "目标角速度不应顶到 ±180 限幅")
        self.assertLess(max_steer, 90.0, "转向输出不应饱和 100%")
        self.assertLess(max_gyro, 60.0)
        self.assertAlmostEqual(-170.0, r["yaw"], delta=1.0)


class CustomLoopTests(unittest.TestCase):
    def test_tracks_target(self):
        gains = {"custom_kp": 1.2, "custom_ki": 0.08, "custom_kd": 0.0}
        m = response_metrics(simulate_step(lambda dt: CustomLoop(None, dt), gains, 40.0, 6.0))
        self.assertLess(m["steady_error"], 2.0)

    def test_default_gains_settle_quickly(self):
        """自定义环默认增益在新 plant 下不能退化为「几秒钟慢爬」。"""
        gains = {"custom_kp": 1.2, "custom_ki": 0.08, "custom_kd": 0.0}
        m = response_metrics(simulate_step(lambda dt: CustomLoop(None, dt), gains, 50.0, 5.0))
        self.assertIsNotNone(m["settling_time_s"])
        self.assertLessEqual(m["settling_time_s"], 1.5)
        self.assertLess(m["overshoot_pct"], 10.0)
        self.assertLess(m["rise_time_s"], 1.0)


class TransportIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_sim_tick_matches_offline_simulation(self):
        from core.bus import DataBus
        from core.protocol import JsonLineProtocol
        from core.transport import TransportManager

        bus = DataBus()
        transport = TransportManager(bus, JsonLineProtocol(bus), {"vehicle": {"display_name": "t"}})
        tel = []
        bus.telemetry.connect(tel.append)
        transport.connect_sim()
        transport.sim_timer.stop()
        transport.set_param("speed_kp", 1.6)
        transport.set_param("speed_ki", 0.12)
        transport.set_param("speed_kd", 0.0)
        for _ in range(5):
            transport._poll()
        self.assertEqual(1.6, transport.sim["params"]["speed_kp"])
        transport.command("target_rpm", 500.0)
        for _ in range(200):
            transport._sim_tick()
        samples = [{"t": i * transport.sim_dt, "target": d["target_rpm"], "actual": d["actual_rpm"]}
                   for i, d in enumerate(tel)]
        self.assertEqual(200, len(samples))
        live = response_metrics(samples)
        offline = speed_metrics(1.6, 0.12, 0.0)
        self.assertLess(abs(live["overshoot_pct"] - offline["overshoot_pct"]), 2.0)
        last = tel[-1]
        for key in ("motor_pwm", "left_rpm", "right_rpm", "fl_rpm", "speed_error", "yaw", "gyro_z",
                    "steering_output", "custom_feedback", "battery", "track_progress"):
            self.assertIn(key, last)
        self.assertNotEqual(0.0, last["motor_pwm"])
        transport.command("emergency_stop", 1)
        self.assertEqual(0.0, transport.sim_loops["speed"].pid.integral)
        transport.shutdown()

    def test_emergency_stop_clears_heading_and_custom_targets(self):
        """急停既 reset 闭环又必须清目标，否则航向环会带着旧目标提前起步。"""
        from core.bus import DataBus
        from core.protocol import JsonLineProtocol
        from core.transport import TransportManager

        bus = DataBus()
        transport = TransportManager(bus, JsonLineProtocol(bus), {"vehicle": {"display_name": "t"}})
        transport.connect_sim()
        transport.sim_timer.stop()
        transport.command("target_yaw", 90.0)
        transport.command("custom_target", 30.0)
        for _ in range(300):
            transport._sim_tick()
        self.assertGreater(transport.sim["yaw"], 45.0)
        transport.command("emergency_stop", 1)
        self.assertEqual(0.0, transport.sim["target_yaw"])
        self.assertEqual(0.0, transport.sim["custom_target"])
        self.assertEqual(0.0, transport.sim_loops["heading"].yaw)
        for _ in range(50):
            transport._sim_tick()
        self.assertAlmostEqual(0.0, transport.sim["yaw"], delta=0.5, msg="急停后 1 s 稳定期内航向不得自行转动")
        self.assertAlmostEqual(0.0, transport.sim["custom_feedback"], delta=0.5)
        transport.shutdown()


if __name__ == "__main__":
    unittest.main()
