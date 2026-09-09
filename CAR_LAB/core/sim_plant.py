"""仿真被控对象与闭环组合：纯 Python、无 Qt、完全确定性。

速度环/航向环/自定义环的 PID 输出真正驱动被控对象（延迟、死区、
惯性、饱和、量化都在这里），噪声与纹波只由仿真时钟 t 决定。
"""

from __future__ import annotations

import math
from collections import deque

from core.angle import angle_error_deg, wrap_deg


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


class PidController:
    """P 作用误差，I 条件抗饱和 + 硬限幅，D 作用测量值并一阶低通。"""

    def __init__(self, kp, ki, kd, out_min, out_max, dt, d_filter_tau=0.05, i_limit=None):
        self.kp = float(kp)
        self.ki = float(ki)
        self.kd = float(kd)
        self.out_min = float(out_min)
        self.out_max = float(out_max)
        self.dt = float(dt)
        self.d_filter_tau = float(d_filter_tau)
        self.i_limit = None if i_limit is None else abs(float(i_limit))
        self.reset()

    def reset(self):
        self.integral = 0.0
        self.d_state = 0.0
        self.prev_measured = None
        self.output = 0.0
        self.saturated = False

    def set_gains(self, kp, ki, kd):
        self.kp = float(kp)
        self.ki = float(ki)
        self.kd = float(kd)

    def update(self, target, measured):
        err = float(target) - float(measured)
        if self.prev_measured is None:
            self.prev_measured = float(measured)
        raw_d = -(float(measured) - self.prev_measured) / self.dt
        self.prev_measured = float(measured)
        alpha = self.dt / max(self.dt, self.d_filter_tau + self.dt)
        self.d_state += (raw_d - self.d_state) * alpha
        # 条件抗饱和：输出已饱和且误差与输出同向时冻结积分
        if not (self.saturated and (err * self.output) > 0.0):
            self.integral += err * self.dt
            if self.i_limit is not None:
                self.integral = _clamp(self.integral, -self.i_limit, self.i_limit)
        unclamped = self.kp * err + self.ki * self.integral + self.kd * self.d_state
        self.output = _clamp(unclamped, self.out_min, self.out_max)
        self.saturated = self.output != unclamped
        return self.output


class _DelayLine:
    def __init__(self, steps, fill=0.0):
        self.steps = max(0, int(steps))
        self.buf = deque([float(fill)] * self.steps, maxlen=max(1, self.steps))

    def push(self, value):
        if self.steps == 0:
            return float(value)
        out = self.buf[0]
        self.buf.append(float(value))
        return out

    def reset(self, fill=0.0):
        self.buf = deque([float(fill)] * self.steps, maxlen=max(1, self.steps))


SPEED_PLANT_DEFAULTS = {
    "gain_rpm_per_pct": 32.0,   # 稳态 rpm / pwm%
    "max_rpm": 3000.0,
    "tau_e": 0.08,              # 电流/转矩一阶滞后 (s)
    "tau_m": 1.0,               # 转速一阶惯性 (s)
    "delay_steps": 5,           # 执行延迟 (采样数)
    "deadzone_pct": 2.0,        # 库仑摩擦死区 (pwm%)
    "encoder_ppr": 2048,
    "ripple_rpm": 0.35,
    "controller_scale": 8.0,    # drive = kp*err + ki*i ; pwm = drive/scale
    "ki_scale": 8.0,            # 积分增益量纲折算，使 ki≈0.1 在秒级见效
    "kd_scale": 1.0,
    "i_limit": 5000.0,
}

YAW_PLANT_DEFAULTS = {
    "k_acc": 9.0,               # 转向输出% -> 角加速度 deg/s²
    "damping": 2.2,             # 阻尼 1/s
    "max_rate": 360.0,
    "delay_steps": 2,
    "gyro_quant": 0.05,         # 陀螺量化 deg/s
    "ripple_rate": 0.08,
    "rate_ki_scale": 12.0,
    "rate_i_limit": 300.0,
    "heading_ki_scale": 4.0,
    "heading_i_limit": 100.0,
    "max_target_rate": 180.0,
}

GENERIC_PLANT_DEFAULTS = {
    "gain": 1.0,
    "tau": 0.25,
    "zeta": 0.9,
    "delay_steps": 2,
    "ki_scale": 36.0,           # 使默认 custom_ki=0.08 在 1 s 内消除比例稳态误差（0.08×36≈2.9）
    "i_limit": 10000.0,
}


def _merge(defaults, cfg):
    out = dict(defaults)
    out.update(cfg or {})
    return out


class MotorPlant:
    """pwm(%) → 延迟 → 摩擦死区 → 转矩一阶滞后 → 转速一阶惯性 → 编码器量化。"""

    def __init__(self, cfg=None, dt=0.02):
        self.cfg = _merge(SPEED_PLANT_DEFAULTS, cfg)
        self.dt = float(dt)
        self.quant_rpm = 60.0 / (float(self.cfg["encoder_ppr"]) * self.dt)
        self.reset()

    def reset(self):
        self.delay = _DelayLine(self.cfg["delay_steps"])
        self.torque = 0.0
        self.true_rpm = 0.0
        self.t = 0.0

    def step(self, pwm, dt=None):
        dt = self.dt if dt is None else float(dt)
        c = self.cfg
        u = self.delay.push(_clamp(float(pwm), -100.0, 100.0))
        dz = float(c["deadzone_pct"])
        if abs(u) < dz:
            u = 0.0
        else:
            u = math.copysign(abs(u) - dz, u)
        target_torque = u * float(c["gain_rpm_per_pct"])
        self.torque += (target_torque - self.torque) * dt / max(dt, float(c["tau_e"]))
        self.true_rpm += (self.torque - self.true_rpm) * dt / max(dt, float(c["tau_m"]))
        self.true_rpm = _clamp(self.true_rpm, -float(c["max_rpm"]), float(c["max_rpm"]))
        self.t += dt
        ripple = float(c["ripple_rpm"]) * (math.sin(self.t * 7.0) + 0.5 * math.sin(self.t * 23.0))
        return round((self.true_rpm + ripple) / self.quant_rpm) * self.quant_rpm


class YawPlant:
    """转向输出% → 延迟 → 角加速度 = k·steer − damping·rate → 航向；陀螺量化。"""

    def __init__(self, cfg=None, dt=0.02):
        self.cfg = _merge(YAW_PLANT_DEFAULTS, cfg)
        self.dt = float(dt)
        self.reset()

    def reset(self):
        self.delay = _DelayLine(self.cfg["delay_steps"])
        self.rate = 0.0
        self.yaw = 0.0
        self.t = 0.0

    def step(self, steer, dt=None):
        dt = self.dt if dt is None else float(dt)
        c = self.cfg
        u = self.delay.push(_clamp(float(steer), -100.0, 100.0))
        acc = float(c["k_acc"]) * u - float(c["damping"]) * self.rate
        self.rate = _clamp(self.rate + acc * dt, -float(c["max_rate"]), float(c["max_rate"]))
        self.yaw = wrap_deg(self.yaw + self.rate * dt)
        self.t += dt
        q = float(c["gyro_quant"])
        ripple = float(c["ripple_rate"]) * math.sin(self.t * 11.0)
        gyro = round((self.rate + ripple) / q) * q if q > 0 else self.rate + ripple
        return gyro, self.yaw


class GenericPlant:
    """二阶惯性 + 延迟：tau²·y'' + 2ζ·tau·y' + y = gain·u。"""

    def __init__(self, cfg=None, dt=0.02):
        self.cfg = _merge(GENERIC_PLANT_DEFAULTS, cfg)
        self.dt = float(dt)
        self.reset()

    def reset(self):
        self.delay = _DelayLine(self.cfg["delay_steps"])
        self.y = 0.0
        self.v = 0.0

    def step(self, u, dt=None):
        dt = self.dt if dt is None else float(dt)
        c = self.cfg
        u = self.delay.push(_clamp(float(u), -100.0, 100.0))
        tau = max(dt, float(c["tau"]))
        acc = (float(c["gain"]) * u - self.y - 2.0 * float(c["zeta"]) * tau * self.v) / (tau * tau)
        self.v += acc * dt
        self.y += self.v * dt
        return self.y


class SpeedLoop:
    """速度 PID(drive) → /controller_scale → pwm → MotorPlant → actual_rpm。"""

    def __init__(self, cfg=None, dt=0.02):
        self.dt = float(dt)
        self.plant = MotorPlant(cfg, dt)
        c = self.plant.cfg
        self.scale = float(c["controller_scale"])
        self.pid = PidController(0.0, 0.0, 0.0, -100.0 * self.scale, 100.0 * self.scale, dt,
                                 i_limit=float(c["i_limit"]))
        self.actual = 0.0
        self.pwm = 0.0

    def set_gains(self, kp, ki, kd):
        c = self.plant.cfg
        self.pid.set_gains(kp, float(ki) * float(c["ki_scale"]), float(kd) * float(c["kd_scale"]))

    def reset(self):
        self.pid.reset()
        self.plant.reset()
        self.actual = 0.0
        self.pwm = 0.0

    def step(self, target, gains=None, dt=None):
        if gains is not None:
            self.set_gains(gains.get("speed_kp", 0.85), gains.get("speed_ki", 0.10), gains.get("speed_kd", 0.01))
        err = float(target) - self.actual
        drive = self.pid.update(target, self.actual)
        self.pwm = _clamp(drive / self.scale, -100.0, 100.0)
        self.actual = self.plant.step(self.pwm, dt)
        return {
            "target_rpm": float(target),
            "actual_rpm": self.actual,
            "speed_error": err,
            "motor_pwm": self.pwm,
            "speed_i": self.pid.integral,
            "target": float(target),
            "actual": self.actual,
            "output": self.pwm,
        }


class HeadingLoop:
    """外环航向 PID → 目标角速度 → 内环角速度 PID → 转向 → YawPlant。"""

    def __init__(self, cfg=None, dt=0.02):
        self.dt = float(dt)
        self.plant = YawPlant(cfg, dt)
        c = self.plant.cfg
        lim = float(c["max_target_rate"])
        self.outer = PidController(0.0, 0.0, 0.0, -lim, lim, dt, i_limit=float(c["heading_i_limit"]))
        self.inner = PidController(0.0, 0.0, 0.0, -100.0, 100.0, dt, i_limit=float(c["rate_i_limit"]))
        self.yaw = 0.0
        self.yaw_unwrapped = 0.0   # 不 wrap 的累计航向：外环 D 项必须吃连续量，跨 ±180° 不能出现差分冲击
        self.gyro = 0.0
        self.target_rate = 0.0
        self.steer = 0.0

    def set_gains(self, heading, rate):
        c = self.plant.cfg
        hk = float(c["heading_ki_scale"])
        rk = float(c["rate_ki_scale"])
        self.outer.set_gains(heading[0], float(heading[1]) * hk, heading[2])
        self.inner.set_gains(rate[0], float(rate[1]) * rk, rate[2])

    def reset(self):
        self.outer.reset()
        self.inner.reset()
        self.plant.reset()
        self.yaw = self.yaw_unwrapped = self.gyro = self.target_rate = self.steer = 0.0

    def step(self, target_yaw, gains=None, dt=None, speed_factor=1.0):
        if gains is not None:
            self.set_gains(
                (gains.get("heading_kp", 2.4), gains.get("heading_ki", 0.0), gains.get("heading_kd", 0.12)),
                (gains.get("yaw_rate_kp", 0.85), gains.get("yaw_rate_ki", 0.06), gains.get("yaw_rate_kd", 0.01)),
            )
        e_yaw = angle_error_deg(target_yaw, self.yaw)
        # 外环以误差形式喂给 PID（target=e_yaw, measured=0 不可用于 D），故 D 直接用航向增量；
        # 测量值用累计航向而非 wrap 后的 yaw，否则穿越 ±180° 时 D 项会出现 ±18000 deg/s 的差分冲击
        rate_cmd = self.outer.update(self.yaw_unwrapped + e_yaw, self.yaw_unwrapped)
        lim = float(self.plant.cfg["max_target_rate"])
        self.target_rate = _clamp(rate_cmd / max(1e-6, float(speed_factor)), -lim, lim)
        self.steer = self.inner.update(self.target_rate, self.gyro)
        prev_yaw = self.yaw
        self.gyro, self.yaw = self.plant.step(self.steer, dt)
        self.yaw_unwrapped += angle_error_deg(self.yaw, prev_yaw)
        return {
            "target_yaw": float(target_yaw),
            "yaw": self.yaw,
            "yaw_error": e_yaw,
            "target_yaw_rate": self.target_rate,
            "gyro_z": self.gyro,
            "steering_output": self.steer,
            "yaw_i": self.outer.integral,
            "rate_i": self.inner.integral,
            "target": float(target_yaw),
            "actual": self.yaw,
            "output": self.steer,
        }


class CustomLoop:
    """自定义环：PID → GenericPlant。"""

    def __init__(self, cfg=None, dt=0.02):
        self.dt = float(dt)
        self.plant = GenericPlant(cfg, dt)
        self.pid = PidController(0.0, 0.0, 0.0, -100.0, 100.0, dt, i_limit=float(self.plant.cfg["i_limit"]))
        self.feedback = 0.0
        self.output = 0.0

    def set_gains(self, kp, ki, kd):
        self.pid.set_gains(kp, float(ki) * float(self.plant.cfg["ki_scale"]), kd)

    def reset(self):
        self.pid.reset()
        self.plant.reset()
        self.feedback = self.output = 0.0

    def step(self, target, gains=None, dt=None):
        if gains is not None:
            self.set_gains(gains.get("custom_kp", 1.2), gains.get("custom_ki", 0.08), gains.get("custom_kd", 0.0))
        err = float(target) - self.feedback
        self.output = self.pid.update(target, self.feedback)
        self.feedback = self.plant.step(self.output, dt)
        return {
            "custom_target": float(target),
            "custom_feedback": self.feedback,
            "custom_error": err,
            "custom_output": self.output,
            "custom_i": self.pid.integral,
            "target": float(target),
            "actual": self.feedback,
            "output": self.output,
        }


def simulate_step(loop_factory, gains, target, duration_s, dt=0.02):
    """离线阶跃仿真：返回 [{"t","target","actual","output"}]。"""
    loop = loop_factory(dt) if callable(loop_factory) else loop_factory
    loop.reset()
    n = int(round(float(duration_s) / dt))
    samples = []
    for i in range(n):
        r = loop.step(target, gains, dt)
        samples.append({"t": i * dt, "target": r["target"], "actual": r["actual"], "output": r["output"]})
    return samples
