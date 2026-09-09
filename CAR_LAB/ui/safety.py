"""硬件操作安全联锁（审计 P0-2 整改核心抽象）。

约定：任何会驱动真实电机/执行机构的入口，在非仿真 transport 上必须先满足
「实车解锁 + 架空确认」才能发命令；页面销毁 / 切车型 / 关窗统一走
dispose() 安全停止。

本模块只放纯逻辑（不依赖 QWidget 展示），UI 形态（勾选框 / 确认框）留在
各页面，guard 提供判定与状态，便于单元测试。
"""

from __future__ import annotations

from typing import Callable


class HardwareOperationGuard:
    """判定一次真实运动操作是否被允许，并跟踪页面的运动忙碌状态。

    - armed: 用户是否已确认「实车 + 架空」（MotorLab 解锁勾选、Chassis
      系列架空确认都映射到这里）。仿真 transport 恒视为已解锁。
    - busy: 页面是否存在进行中的运动任务（MainWindow 在切车型 / 关窗 /
      断开前据此决定是否需要先安全停止）。
    - clamp_motion: 统一限幅，避免各页面各自硬编码超物理范围。
    """

    def __init__(self, kind: str | None = None):
        self.kind = kind or "sim"
        self._armed = False
        self._busy = False
        self._busy_reason = ""

    def sync_kind(self, kind: str | None) -> None:
        """transport.kind 随连接状态变化（sim/serial/ble/tcp/None），
        每次操作前同步一次，guard 不持有 transport 引用。"""
        if kind is not None:
            self.kind = kind

    # -- transport 判定 -------------------------------------------------

    @property
    def is_sim(self) -> bool:
        return self.kind == "sim"

    @property
    def requires_hardware_confirmation(self) -> bool:
        """非仿真 transport 上的运动操作必须经过解锁 / 架空确认。"""
        return not self.is_sim

    # -- 解锁 / 架空 ----------------------------------------------------

    @property
    def armed(self) -> bool:
        return True if self.is_sim else self._armed

    def arm(self) -> None:
        self._armed = True

    def disarm(self) -> None:
        self._armed = False

    def require_armed(self) -> tuple[bool, str]:
        """返回 (是否允许, 未允许原因)。仿真恒允许；实车需先解锁架空。"""
        if self.is_sim:
            return True, ""
        if not self._armed:
            return False, "真实电机会动作：请先架空车辆并确认解锁。"
        return True, ""

    # -- busy 状态（供 MainWindow 安全收口）-----------------------------

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def busy_reason(self) -> str:
        return self._busy_reason

    def set_busy(self, busy: bool, reason: str = "") -> None:
        self._busy = bool(busy)
        self._busy_reason = reason if busy else ""

    # -- 限幅 -----------------------------------------------------------

    @staticmethod
    def clamp_motion(value: float, low: float | None, high: float | None) -> float:
        """限幅到 [low, high]；缺省边界不裁剪。"""
        if low is not None:
            value = max(float(low), value)
        if high is not None:
            value = min(float(high), value)
        return value

    # -- 兜底停止 -------------------------------------------------------

    @staticmethod
    def defensive_stop(cmd_fn: Callable) -> None:
        """调用紧急停止命令。cmd_fn 形如 lambda key, value: transport.command(...)。"""
        cmd_fn("emergency_stop", True)
