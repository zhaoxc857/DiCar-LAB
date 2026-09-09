"""系统辨识与经典整定：纯 Python、无第三方依赖、完全确定性。

对速度环被控对象 u(pwm%)→y(rpm) 拟合一阶+纯滞后（FOPDT）离散模型
    y[k+1] = a·y[k] + b·u[k-d]
再按 IMC(SIMC)/Ziegler-Nichols/Cohen-Coon 给出并联 PID 参数，
最后映射到本项目控制器的 kp/ki/kd 约定。
"""

from __future__ import annotations

import math

MIN_SAMPLES = 20
_EPS = 1e-6


def _median(values):
    s = sorted(values)
    n = len(s)
    if n == 0:
        return 0.0
    mid = n // 2
    return s[mid] if n % 2 else 0.5 * (s[mid - 1] + s[mid])


def _resample(ts, us, ys, dt):
    """按 dt 线性重采样到等间隔网格（起点为 ts[0]）。"""
    n = int(math.floor((ts[-1] - ts[0]) / dt)) + 1
    out_u, out_y = [], []
    j = 0
    for i in range(n):
        t = ts[0] + i * dt
        while j + 1 < len(ts) - 1 and ts[j + 1] <= t:
            j += 1
        t0, t1 = ts[j], ts[j + 1]
        w = 0.0 if t1 <= t0 else max(0.0, min(1.0, (t - t0) / (t1 - t0)))
        out_u.append(us[j] + (us[j + 1] - us[j]) * w)
        out_y.append(ys[j] + (ys[j + 1] - ys[j]) * w)
    return out_u, out_y


def _lstsq2(us, ys, d):
    """对给定延迟 d 求解 y[k+1] = a·y[k] + b·u[k-d] 的最小二乘（2×2 正规方程）。"""
    syy = syu = suu = sy1y = sy1u = 0.0
    rows = 0
    for k in range(d, len(ys) - 1):
        y, u, y1 = ys[k], us[k - d], ys[k + 1]
        syy += y * y
        syu += y * u
        suu += u * u
        sy1y += y1 * y
        sy1u += y1 * u
        rows += 1
    det = syy * suu - syu * syu
    if rows < 3 or abs(det) < 1e-12:
        return None
    a = (sy1y * suu - sy1u * syu) / det
    b = (syy * sy1u - syu * sy1y) / det
    sse = 0.0
    mean = sum(ys[d + 1:]) / rows
    sst = 0.0
    for k in range(d, len(ys) - 1):
        pred = a * ys[k] + b * us[k - d]
        sse += (ys[k + 1] - pred) ** 2
        sst += (ys[k + 1] - mean) ** 2
    r2 = 1.0 - sse / sst if sst > 0 else 0.0
    return a, b, sse, r2


def _fail(reason, **diag):
    out = {"reason": reason}
    out.update(diag)
    return out


def fit_fopdt(samples, u_key="output", y_key="actual", t_key="t", max_delay_s=0.5):
    """拟合 FOPDT 模型；成功返回 reason=None 的模型字典，失败返回带 reason 的字典。"""
    try:
        ts = [float(s[t_key]) for s in samples]
        us = [float(s[u_key]) for s in samples]
        ys = [float(s[y_key]) for s in samples]
    except (KeyError, TypeError, ValueError) as exc:
        return _fail(f"样本字段无效: {exc}")
    n = len(ts)
    if n < MIN_SAMPLES:
        return _fail(f"样本不足: {n} < {MIN_SAMPLES}", n=n)
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    if any(g <= 0 for g in gaps):
        return _fail("时间戳非单调递增", n=n)
    if max(us) - min(us) <= _EPS:
        return _fail("输入无激励", n=n)
    if max(ys) - min(ys) <= _EPS:
        return _fail("输出无变化", n=n)
    dt = _median(gaps)
    if dt <= 0:
        return _fail("采样间隔无效", n=n)
    if any(abs(g - dt) > 0.05 * dt for g in gaps):
        us, ys = _resample(ts, us, ys, dt)
        if len(ys) < MIN_SAMPLES:
            return _fail(f"重采样后样本不足: {len(ys)} < {MIN_SAMPLES}", n=n, dt=dt)

    d_max = max(0, int(round(max_delay_s / dt)))
    d_max = min(d_max, max(0, len(ys) - MIN_SAMPLES))
    best = None
    for d in range(d_max + 1):
        res = _lstsq2(us, ys, d)
        if res is None:
            continue
        a, b, sse, r2 = res
        if best is None or sse < best[2]:
            best = (a, b, sse, r2, d)
    if best is None:
        return _fail("最小二乘退化", n=n, dt=dt)
    a, b, _sse, r2, d = best
    if not (0.0 < a < 1.0):
        return _fail(f"极点不在 (0,1) 内: a={a:.4f}", n=n, dt=dt, a=a, b=b)
    K = b / (1.0 - a)
    tau = -dt / math.log(a)
    if not math.isfinite(K) or not math.isfinite(tau) or tau <= 0:
        return _fail("模型参数非有限值", n=n, dt=dt, a=a, b=b)
    return {
        "K": K,
        "tau": tau,
        "delay": d * dt,
        "fit_r2": r2,
        "dt": dt,
        "n": len(ys),
        "reason": None,
    }


def tune_from_fopdt(model, method="imc", lam=None):
    """由 FOPDT 模型给出并联形式 (kc, ti, td)；kc 单位 pwm%/rpm，ti/td 秒。"""
    K = float(model["K"])
    tau = float(model["tau"])
    dt = float(model.get("dt", 0.02))
    delay = max(float(model.get("delay", 0.0)), dt)
    if abs(K) < _EPS:
        raise ValueError("模型增益 K 为零")
    method = str(method).lower()
    if method == "imc":
        lam = max(tau / 2.0, 2.0 * delay, dt) if lam is None else float(lam)
        kc = tau / (K * (lam + delay))
        ti = min(tau, 4.0 * (lam + delay))
        td = 0.0
        note = f"SIMC PI, λ={lam:.3f}s"
    elif method == "zn":
        kc = 1.2 * tau / (K * delay)
        ti = 2.0 * delay
        td = 0.5 * delay
        note = "Ziegler-Nichols 开环 PID"
    elif method in ("cc", "cohen_coon", "cohen-coon"):
        r = delay / tau
        kc = (tau / (K * delay)) * (4.0 / 3.0 + r / 4.0)
        ti = delay * (32.0 + 6.0 * r) / (13.0 + 8.0 * r)
        td = delay * 4.0 / (11.0 + 2.0 * r)
        note = "Cohen-Coon PID"
    else:
        raise ValueError(f"未知整定方法: {method}")
    return {"kc": kc, "ti": ti, "td": td, "method": method, "note": note}


def to_user_gains(tuning, controller_scale=8.0, ki_scale=8.0):
    """并联 (kc, ti, td) → 本项目控制器 kp/ki/kd 约定。"""
    kc = float(tuning["kc"])
    ti = tuning.get("ti")
    td = float(tuning.get("td") or 0.0)
    kp = kc * controller_scale
    ki = 0.0 if not ti else (kc / float(ti)) * controller_scale / ki_scale
    kd = kc * td * controller_scale
    return {"kp": kp, "ki": ki, "kd": kd}


def identify_and_tune(samples, method="imc", controller_scale=8.0, ki_scale=8.0):
    """辨识 + 整定一步到位；失败时返回 {"model": {"reason": ...}}。"""
    model = fit_fopdt(samples)
    if model.get("reason") is not None:
        return {"model": model}
    tuning = tune_from_fopdt(model, method)
    gains = to_user_gains(tuning, controller_scale, ki_scale)
    return {"model": model, "tuning": tuning, "gains": gains}
