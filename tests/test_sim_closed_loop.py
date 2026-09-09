import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.missions import MISSIONS, evaluate_mission
from core.sim_plant import HeadingLoop, SpeedLoop, simulate_step

BY_KEY = {m["key"]: m for m in MISSIONS}

TWO_STAR = {
    "speed_overshoot": {"speed_kp": 0.8, "speed_ki": 0.10, "speed_kd": 0.02},
    "speed_response": {"speed_kp": 1.0, "speed_ki": 0.10, "speed_kd": 0.02},
    "heading_settle": {"heading_kp": 3.5, "heading_ki": 0.0, "heading_kd": 0.20},
}


def offline_samples(mission, params):
    factory = (lambda dt: SpeedLoop(None, dt)) if mission["loop"] == "speed" else (lambda dt: HeadingLoop(None, dt))
    raw = simulate_step(factory, params, float(mission["step"]["value"]), float(mission["collect_s"]))
    return [{"t": s["t"], mission["target_key"]: s["target"], mission["sample_key"]: s["actual"]} for s in raw]


def offline_result(mission, params):
    return evaluate_mission(mission, offline_samples(mission, params))


def run_mission_on_transport(transport, bus, mission, params, reset=True):
    """复刻 ui/missions.py 的流程：注入参数 → 稳定 1s → 阶跃 → 采集 → 评判。

    reset=True 先发 emergency_stop 让仿真环路回到零状态；否则上一关的
    残余转速/航向/积分会带入本关（tau_m=1s，1s 稳定期远不够回零）。
    """
    samples = []
    collecting = [False]

    def on_tel(data):
        if collecting[0]:
            samples.append({
                "t": transport.sim["t"],
                mission["target_key"]: data.get(mission["target_key"], 0.0),
                mission["sample_key"]: data.get(mission["sample_key"], 0.0),
            })

    bus.telemetry.connect(on_tel)
    try:
        if reset:
            transport.command("emergency_stop", 1)
        for key, value in params.items():
            transport.set_param(key, value)
        for _ in range(len(params) + 2):
            transport._poll()
        for _ in range(50):
            transport._sim_tick()
        collecting[0] = True
        transport.command(mission["step"]["key"], float(mission["step"]["value"]))
        for _ in range(int(round(mission["collect_s"] / transport.sim_dt))):
            transport._sim_tick()
        collecting[0] = False
        transport.command(mission["step"]["key"], 0.0)
    finally:
        bus.telemetry.disconnect(on_tel)
    return evaluate_mission(mission, samples)


class OfflineMissionTests(unittest.TestCase):
    def test_initial_params_fail_every_mission(self):
        for mission in MISSIONS:
            result = offline_result(mission, mission["param_setup"])
            self.assertFalse(result["passed"], mission["key"])
            self.assertEqual(0, result["stars"], mission["key"])

    def test_reference_solution_passes_every_mission(self):
        for mission in MISSIONS:
            result = offline_result(mission, mission["reference_solution"])
            self.assertTrue(result["passed"], (mission["key"], result["detail"]))
            self.assertGreaterEqual(result["stars"], 1, mission["key"])

    def test_two_star_solutions(self):
        for key, params in TWO_STAR.items():
            result = offline_result(BY_KEY[key], params)
            self.assertEqual(2, result["stars"], (key, result["detail"]))

    def test_mission1_brief_matches_behaviour(self):
        m = offline_result(BY_KEY["speed_overshoot"], BY_KEY["speed_overshoot"]["param_setup"])["metrics"]
        self.assertGreater(m["overshoot_pct"], 15.0)

    def test_mission2_brief_matches_behaviour(self):
        m = offline_result(BY_KEY["speed_response"], BY_KEY["speed_response"]["param_setup"])["metrics"]
        self.assertGreater(m["rise_time_s"], 0.8)
        self.assertLess(m["overshoot_pct"], 5.0)

    def test_mission3_brief_matches_behaviour(self):
        m = offline_result(BY_KEY["heading_settle"], BY_KEY["heading_settle"]["param_setup"])["metrics"]
        self.assertTrue(m["settling_time_s"] is None or m["settling_time_s"] > 2.5)


class DefaultGainTests(unittest.TestCase):
    def test_speed_defaults_are_well_behaved(self):
        m = offline_result(BY_KEY["speed_overshoot"], {"speed_kp": 0.85, "speed_ki": 0.10, "speed_kd": 0.01})["metrics"]
        self.assertLess(m["overshoot_pct"], 10.0)
        self.assertLess(m["steady_error"], 3.0)

    def test_heading_defaults_settle_within_3s(self):
        gains = {"heading_kp": 2.4, "heading_ki": 0.0, "heading_kd": 0.12,
                 "yaw_rate_kp": 0.85, "yaw_rate_ki": 0.06, "yaw_rate_kd": 0.01}
        m = offline_result(BY_KEY["heading_settle"], gains)["metrics"]
        self.assertIsNotNone(m["settling_time_s"])
        self.assertLess(m["settling_time_s"], 3.0)


class TransportEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _transport(self):
        from core.bus import DataBus
        from core.protocol import JsonLineProtocol
        from core.transport import TransportManager

        bus = DataBus()
        transport = TransportManager(bus, JsonLineProtocol(bus), {"vehicle": {"display_name": "t"}})
        transport.connect_sim()
        transport.sim_timer.stop()
        return bus, transport

    def test_every_mission_initial_fails_and_reference_passes(self):
        bus, transport = self._transport()
        try:
            for mission in MISSIONS:
                initial = run_mission_on_transport(transport, bus, mission, mission["param_setup"])
                self.assertFalse(initial["passed"], (mission["key"], initial["detail"]))
                reference = run_mission_on_transport(transport, bus, mission, mission["reference_solution"])
                self.assertTrue(reference["passed"], (mission["key"], reference["detail"]))
                self.assertGreaterEqual(reference["stars"], 1, mission["key"])
                two_star = run_mission_on_transport(transport, bus, mission, TWO_STAR[mission["key"]])
                self.assertEqual(2, two_star["stars"], (mission["key"], two_star["detail"]))
                for key, value in TWO_STAR[mission["key"]].items():
                    self.assertEqual(value, transport.sim["params"][key])
        finally:
            transport.shutdown()

    def test_one_second_settle_does_not_clear_previous_mission_state(self):
        bus, transport = self._transport()
        try:
            m1, m3 = BY_KEY["speed_overshoot"], BY_KEY["heading_settle"]
            run_mission_on_transport(transport, bus, m1, m1["param_setup"])
            for _ in range(50):
                transport._sim_tick()
            self.assertGreater(abs(transport.sim["actual_rpm"]), 20.0)
            run_mission_on_transport(transport, bus, m3, m3["reference_solution"])
            for _ in range(50):
                transport._sim_tick()
            self.assertGreater(abs(transport.sim["yaw"]), 5.0)
            transport.command("emergency_stop", 1)
            transport._sim_tick()
            self.assertLess(abs(transport.sim["actual_rpm"]), 1.0)
            self.assertLess(abs(transport.sim["yaw"]), 0.1)
        finally:
            transport.shutdown()

    def test_live_metrics_match_offline(self):
        bus, transport = self._transport()
        try:
            mission = BY_KEY["speed_overshoot"]
            live = run_mission_on_transport(transport, bus, mission, mission["param_setup"])["metrics"]
            offline = offline_result(mission, mission["param_setup"])["metrics"]
            self.assertLess(abs(live["overshoot_pct"] - offline["overshoot_pct"]), 2.0)
            self.assertLess(abs(live["steady_error"] - offline["steady_error"]), 1.0)
        finally:
            transport.shutdown()


if __name__ == "__main__":
    unittest.main()
