import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.metrics import response_metrics
from core.sim_plant import MotorPlant, SpeedLoop, simulate_step
from core.sysid import fit_fopdt, identify_and_tune, to_user_gains, tune_from_fopdt


def open_loop_step(pwm=20.0, dt=0.02, duration=4.0):
    plant = MotorPlant(None, dt)
    samples = []
    n = int(round(duration / dt))
    for i in range(n):
        u = 0.0 if i < 10 else pwm
        y = plant.step(u)
        samples.append({"t": i * dt, "output": u, "actual": y})
    return samples


class FitFopdtTests(unittest.TestCase):
    def test_open_loop_step_identifies_motor_plant(self):
        m = fit_fopdt(open_loop_step())
        self.assertIsNone(m["reason"])
        self.assertLess(abs(m["K"] - 32.0) / 32.0, 0.15)
        self.assertLess(abs(m["tau"] - 1.0) / 1.0, 0.30)
        self.assertGreaterEqual(m["delay"], 0.06)
        self.assertLessEqual(m["delay"], 0.25)
        self.assertGreater(m["fit_r2"], 0.95)
        self.assertAlmostEqual(m["dt"], 0.02)

    def test_uneven_timestamps_are_resampled(self):
        samples = open_loop_step()
        for i, s in enumerate(samples):
            s["t"] += 0.004 * ((i % 3) - 1)
        m = fit_fopdt(samples)
        self.assertIsNone(m["reason"])
        self.assertLess(abs(m["K"] - 32.0) / 32.0, 0.15)

    def test_too_few_samples(self):
        m = fit_fopdt(open_loop_step()[:10])
        self.assertIn("reason", m)
        self.assertIsNotNone(m["reason"])

    def test_no_excitation(self):
        samples = [{"t": i * 0.02, "output": 5.0, "actual": 1.0 * i} for i in range(50)]
        m = fit_fopdt(samples)
        self.assertIsNotNone(m["reason"])

    def test_non_monotonic_time(self):
        samples = open_loop_step()
        samples[30]["t"] = samples[10]["t"]
        m = fit_fopdt(samples)
        self.assertIsNotNone(m["reason"])


class TuningTests(unittest.TestCase):
    def test_to_user_gains_math(self):
        g = to_user_gains({"kc": 0.05, "ti": 0.5, "td": 0.1}, controller_scale=8.0, ki_scale=8.0)
        self.assertAlmostEqual(g["kp"], 0.4)
        self.assertAlmostEqual(g["ki"], 0.1)
        self.assertAlmostEqual(g["kd"], 0.04)
        self.assertEqual(to_user_gains({"kc": 0.05, "ti": None, "td": 0.0})["ki"], 0.0)
        self.assertEqual(to_user_gains({"kc": 0.05, "ti": 0.0})["ki"], 0.0)

    def test_imc_formulas(self):
        model = {"K": 32.0, "tau": 1.0, "delay": 0.1, "dt": 0.02}
        t = tune_from_fopdt(model, "imc")
        lam = 0.5
        self.assertAlmostEqual(t["kc"], 1.0 / (32.0 * (lam + 0.1)))
        self.assertAlmostEqual(t["ti"], 1.0)
        self.assertEqual(t["td"], 0.0)
        for method in ("zn", "cc"):
            r = tune_from_fopdt(model, method)
            self.assertGreater(r["kc"], 0)
            self.assertGreater(r["ti"], 0)
            self.assertGreater(r["td"], 0)

    def test_unknown_method_raises(self):
        with self.assertRaises(ValueError):
            tune_from_fopdt({"K": 32.0, "tau": 1.0, "delay": 0.1, "dt": 0.02}, "magic")

    def test_identify_and_tune_closed_loop(self):
        result = identify_and_tune(open_loop_step(), method="imc")
        self.assertIsNone(result["model"]["reason"])
        g = result["gains"]
        gains = {"speed_kp": g["kp"], "speed_ki": g["ki"], "speed_kd": g["kd"]}
        m = response_metrics(simulate_step(lambda dt: SpeedLoop(None, dt), gains, 500.0, 4.0))
        self.assertLess(m["overshoot_pct"], 20.0)
        self.assertIsNotNone(m["settling_time_s"])
        self.assertLess(m["settling_time_s"], 3.0)

    def test_identify_and_tune_failure_shape(self):
        result = identify_and_tune(open_loop_step()[:5])
        self.assertIn("reason", result["model"])
        self.assertNotIn("gains", result)


if __name__ == "__main__":
    unittest.main()
