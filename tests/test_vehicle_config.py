"""车型配置校验增强测试（P2-4）。

覆盖：结构类型错误、vehicle.id 缺失、芯片族/连接类型非法、default 非数值
→ severity=error；合法配置（全部内置车型 YAML）不新增 error（防误伤）。
"""

import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.config import (
    list_vehicle_files,
    load_vehicle_config,
    validate_vehicle_config,
)


class VehicleConfigValidationTests(unittest.TestCase):
    def _errors(self, cfg):
        return [i["message"] for i in validate_vehicle_config(cfg)
                if i.get("severity") == "error"]

    def _clean(self):
        # 最小合法配置骨架
        return {
            "vehicle": {"id": "car1", "display_name": "测试车"},
            "transport": {"type": "serial", "port": "COM3", "baudrate": 115200},
            "parameters": [{"key": "speed_kp", "label": "Kp", "default": 1.0}],
        }

    def test_clean_config_has_no_errors(self):
        self.assertEqual([], self._errors(self._clean()))

    def test_missing_vehicle_id_is_error(self):
        cfg = self._clean()
        del cfg["vehicle"]["id"]
        self.assertIn("vehicle.id", self._errors(cfg)[0])

    def test_parameters_must_be_object_list(self):
        cfg = self._clean()
        cfg["parameters"] = ["not-a-dict"]
        errors = self._errors(cfg)
        self.assertTrue(any("parameters 必须是对象列表" in e for e in errors))
        # 结构损坏也不得让 validate 崩溃
        cfg["parameters"] = [{"key": "k"}, 123]
        self.assertTrue(any("parameters 必须是对象列表" in e for e in self._errors(cfg)))

    def test_motors_and_axes_must_be_object_lists(self):
        cfg = self._clean()
        cfg["chassis_debug"] = {"motors": "broken"}
        self.assertTrue(any("motors" in e for e in self._errors(cfg)))
        cfg = self._clean()
        cfg["chassis_motion"] = {"axes": [1, 2]}
        self.assertTrue(any("axes" in e for e in self._errors(cfg)))

    def test_unknown_flash_family_is_error(self):
        cfg = self._clean()
        cfg["flash"] = {"family": "STM32H7"}
        self.assertTrue(any("未知芯片族" in e for e in self._errors(cfg)))
        cfg["flash"] = {"family": "MSPM0G3507"}
        self.assertNotIn("未知芯片族", ";".join(self._errors(cfg)))
        # 缺失 family 不报（多数车型无烧录族定义）
        del cfg["flash"]
        self.assertEqual([], self._errors(cfg))

    def test_unknown_transport_type_is_error(self):
        cfg = self._clean()
        cfg["transport"]["type"] = "wifi"
        self.assertTrue(any("未知连接类型" in e for e in self._errors(cfg)))
        cfg["transport"]["type"] = "bluetooth_serial"
        self.assertEqual([], self._errors(cfg))

    def test_invalid_transport_and_channel_lists_do_not_crash_validation(self):
        cfg = self._clean()
        cfg.update({"transport": "can", "telemetry": ["oops"], "controls": [4]})
        self.assertGreaterEqual(len(self._errors(cfg)), 3)

    def test_non_numeric_default_is_error(self):
        cfg = self._clean()
        cfg["parameters"] = [{"key": "k1", "default": "fast"}]
        self.assertTrue(any("default 必须是数值" in e for e in self._errors(cfg)))
        cfg["parameters"] = [{"key": "k1", "default": 3.5}]
        self.assertEqual([], self._errors(cfg))


class BuiltinVehicleProfilesTest(unittest.TestCase):
    """全部内置车型配置在增强校验下不得出现 error（fail-closed 防误伤基准）。"""

    def test_all_builtin_vehicles_stay_error_free(self):
        files = list_vehicle_files()
        self.assertGreaterEqual(len(files), 10, "内置车型配置应齐全")
        bad = []
        for path in files:
            cfg = load_vehicle_config(path)
            errors = [i["message"] for i in validate_vehicle_config(cfg)
                      if i.get("severity") == "error"]
            if errors:
                bad.append((path.name, errors))
        self.assertEqual([], bad, "增强校验不得误伤任何内置车型配置")


if __name__ == "__main__":
    unittest.main()
