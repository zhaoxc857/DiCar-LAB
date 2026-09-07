"""P0-2 硬件操作联锁回归测试。

guard 纯逻辑：仿真免解锁、实车需 arm、限幅、busy 状态、defensive_stop。
三页面（motor_lab / chassis_debug / chassis_motion）：实车确认关卡生效、
dispose() 对进行中的运动发急停、is_busy() 语义正确。
"""

import os
import sys
import unittest
import unittest.mock
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from PySide6.QtWidgets import QApplication, QMessageBox

from core.bus import DataBus
from ui.safety import HardwareOperationGuard


class FakeTransport:
    """记录 command/set_param 的假 transport；kind 可变以模拟连接状态。"""

    def __init__(self, kind="sim"):
        self.kind = kind
        self.commands = []
        self.params = []
        self.connected = True

    def command(self, key, value):
        self.commands.append((key, value))

    def set_param(self, key, value):
        self.params.append((key, value))

    def get_param(self, *_a, **_k):
        pass

    def disconnect(self):
        self.connected = False
        self.kind = None


class HardwareOperationGuardTests(unittest.TestCase):
    def test_sim_is_always_armed(self):
        guard = HardwareOperationGuard("sim")
        self.assertTrue(guard.is_sim)
        self.assertTrue(guard.armed, "仿真车无需解锁")
        ok, reason = guard.require_armed()
        self.assertTrue(ok)
        self.assertEqual("", reason)

    def test_real_hardware_requires_arm(self):
        guard = HardwareOperationGuard("serial")
        self.assertFalse(guard.is_sim)
        self.assertFalse(guard.armed)
        ok, reason = guard.require_armed()
        self.assertFalse(ok)
        self.assertIn("架空", reason)
        guard.arm()
        ok, _ = guard.require_armed()
        self.assertTrue(ok)
        guard.disarm()
        self.assertFalse(guard.require_armed()[0])

    def test_sync_kind_updates_with_connection(self):
        guard = HardwareOperationGuard(None)
        self.assertTrue(guard.is_sim, "未连接时按 sim 处理，避免空转弹窗")
        guard.sync_kind("ble")
        self.assertFalse(guard.is_sim)
        guard.sync_kind("sim")
        self.assertTrue(guard.is_sim)

    def test_clamp_motion_respects_bounds(self):
        self.assertEqual(50.0, HardwareOperationGuard.clamp_motion(50.0, -100, 100))
        self.assertEqual(100.0, HardwareOperationGuard.clamp_motion(500.0, -100, 100))
        self.assertEqual(-100.0, HardwareOperationGuard.clamp_motion(-500.0, -100, 100))
        # 缺省边界不裁剪
        self.assertEqual(500.0, HardwareOperationGuard.clamp_motion(500.0, None, None))
        self.assertEqual(30.0, HardwareOperationGuard.clamp_motion(30.0, None, 100))

    def test_busy_tracking(self):
        guard = HardwareOperationGuard("serial")
        self.assertFalse(guard.busy)
        guard.set_busy(True, "测试运行中")
        self.assertTrue(guard.busy)
        self.assertEqual("测试运行中", guard.busy_reason)
        guard.set_busy(False)
        self.assertFalse(guard.busy)
        self.assertEqual("", guard.busy_reason)

    def test_defensive_stop_emits_emergency_stop(self):
        sent = []

        def cmd(key, value):
            sent.append((key, value))

        HardwareOperationGuard.defensive_stop(cmd)
        self.assertEqual([("emergency_stop", True)], sent)


MOTOR_CONFIG = {
    "chassis_debug": {
        "motors": [
            {
                "key": "m1",
                "label": "M1",
                "rpm_key": "rpm1",
                "encoder_key": "enc1",
            }
        ]
    }
}
MOTION_CONFIG = {
    "chassis_motion": {
        "axes": [
            {"key": "vx", "label": "Vx", "unit": "m/s", "command_key": "cmd_vx"},
        ]
    }
}


class MotionPageSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _bus(self):
        return DataBus()

    # -- motor_lab -------------------------------------------------------

    def test_motor_lab_sim_runs_without_unlock_and_dispose_estops(self):
        from ui.motor_lab import MotorLab

        transport = FakeTransport("sim")
        page = MotorLab(self._bus(), transport, MOTOR_CONFIG)
        page._run(50.0)
        self.assertTrue(page.is_busy(), "非零指令后应标记为驱动中")
        page.dispose()
        self.assertEqual(("emergency_stop", True), transport.commands[-1])
        self.assertFalse(page.is_busy())

    def test_motor_lab_real_hardware_requires_unlock(self):
        from ui.motor_lab import MotorLab

        transport = FakeTransport("serial")
        page = MotorLab(self._bus(), transport, MOTOR_CONFIG)
        with unittest.mock.patch(
            "ui.motor_lab.QMessageBox.warning",
        ) as warn:
            page._run(50.0)
        warn.assert_called_once()
        self.assertEqual([], transport.commands, "未解锁不得驱动真实电机")
        # 勾选解锁后放行
        page.unlock.setChecked(True)
        page._run(50.0)
        self.assertEqual(1, len(transport.commands))
        self.assertTrue(page.is_busy())
        page.dispose()
        self.assertEqual(("emergency_stop", True), transport.commands[-1])

    def test_motor_lab_pwm_mode_limits_input_range(self):
        from ui.motor_lab import MotorLab, PWM_PERCENT_LIMIT

        page = MotorLab(self._bus(), FakeTransport("sim"), MOTOR_CONFIG)
        # 默认 PWM % 模式：上限必须是 ±100（物理百分比），不是 ±10000
        self.assertEqual(-PWM_PERCENT_LIMIT, page.value.minimum())
        self.assertEqual(PWM_PERCENT_LIMIT, page.value.maximum())
        page.mode.setCurrentText("目标 RPM")
        self.assertEqual(10000, page.value.maximum())

    # -- chassis_debug ----------------------------------------------------

    def test_chassis_debug_real_hardware_consistency_requires_confirmation(self):
        from ui.chassis_debug import ChassisDebugPage

        transport = FakeTransport("serial")
        page = ChassisDebugPage(self._bus(), transport, MOTOR_CONFIG)
        with unittest.mock.patch(
            "ui.chassis_debug.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ) as ask:
            page._start_consistency()
        ask.assert_called_once()
        self.assertEqual([], transport.commands, "未确认不得驱动全部电机")
        self.assertFalse(page.is_busy())

        with unittest.mock.patch(
            "ui.chassis_debug.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._start_consistency()
        self.assertTrue(page.is_busy(), "一致性测试进行中应标记忙碌")
        self.assertTrue(any(k == "m1" for k, _ in transport.commands))
        page.dispose()
        self.assertEqual(("emergency_stop", True), transport.commands[-1])
        self.assertFalse(page.is_busy())

    def test_chassis_debug_sim_skips_confirmation(self):
        from ui.chassis_debug import ChassisDebugPage

        transport = FakeTransport("sim")
        page = ChassisDebugPage(self._bus(), transport, MOTOR_CONFIG)
        with unittest.mock.patch("ui.chassis_debug.QMessageBox.question") as ask:
            page._start_consistency()
        ask.assert_not_called()
        self.assertTrue(page.is_busy())
        page.dispose()
        self.assertEqual(("emergency_stop", True), transport.commands[-1])

    # -- chassis_motion ----------------------------------------------------

    def test_chassis_motion_real_hardware_first_target_requires_confirmation(self):
        from ui.chassis_motion import ChassisMotionPage

        transport = FakeTransport("serial")
        page = ChassisMotionPage(self._bus(), transport, MOTION_CONFIG)
        axis = MOTION_CONFIG["chassis_motion"]["axes"][0]
        with unittest.mock.patch(
            "ui.chassis_motion.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ) as ask:
            page._send_target(axis, 1.0)
        ask.assert_called_once()
        self.assertEqual([], transport.commands)
        self.assertFalse(page.is_busy())

        # 确认后放行；同一页面后续发送不再重复询问
        with unittest.mock.patch(
            "ui.chassis_motion.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ) as ask:
            page._send_target(axis, 1.0)
        self.assertEqual(1, ask.call_count)
        self.assertIn(("cmd_vx", 1.0), transport.commands)
        self.assertTrue(page.is_busy())
        page.dispose()
        self.assertEqual(("emergency_stop", True), transport.commands[-1])
        self.assertFalse(page.is_busy())

    def test_chassis_motion_zero_target_clears_busy(self):
        from ui.chassis_motion import ChassisMotionPage

        transport = FakeTransport("sim")
        page = ChassisMotionPage(self._bus(), transport, MOTION_CONFIG)
        axis = MOTION_CONFIG["chassis_motion"]["axes"][0]
        page._send_target(axis, 1.0)
        self.assertTrue(page.is_busy())
        page._send_target(axis, 0.0)
        self.assertFalse(page.is_busy(), "目标归零后不应再视为忙碌")


if __name__ == "__main__":
    unittest.main()
