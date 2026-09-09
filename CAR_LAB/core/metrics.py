from __future__ import annotations
import math

# 评分权重：rmse/steady 以目标幅值归一化后的百分比计，rise/settling 以秒计
DEFAULT_SCORE_WEIGHTS = {
    "rmse_pct": 1.0,
    "steady_pct": 1.2,
    "overshoot_pct": 3.0,
    "rise_s": 20.0,
    "settling_s": 12.0,
    "crossings": 8.0,
}

STEADY_MIN_WINDOW_S = 0.3
STEADY_MIN_SAMPLES = 3
# 阶跃幅值低于目标的这一比例时，超调/上升/整定完全由噪声决定，不再计算
MIN_STEP_AMPLITUDE_RATIO = 1e-3


def _steady_window(ts, min_window_s=STEADY_MIN_WINDOW_S, min_samples=STEADY_MIN_SAMPLES):
    """稳态窗口样本数：末尾 20%，且至少覆盖 min_window_s、至少 min_samples 个样本。"""
    n = len(ts)
    count = max(min_samples, n // 5)
    t_end = ts[-1]
    i = n - 1
    while i > 0 and t_end - ts[i] < min_window_s:
        i -= 1
    count = max(count, n - i)
    return min(n, count)


def _first_cross(ts, values, level, hold=2):
    """首次「连续 hold 个样本 ≥ level」的起始时刻；样本数不足 hold 时退化为单点判定。"""
    if len(values) < hold:
        for t, v in zip(ts, values):
            if v >= level:
                return t
        return None
    run = 0
    for i, v in enumerate(values):
        run = run + 1 if v >= level else 0
        if run >= hold:
            return ts[i - hold + 1]
    return None


def _settling_time(ts, rs, ys, tol):
    """反向扫描最后一个出带样本：末样本出带 → None；全程在带 → 0.0。"""
    n = len(ys)
    k = n - 1
    while k >= 0 and abs(rs[k] - ys[k]) <= tol:
        k -= 1
    if k < 0:
        return 0.0
    if k == n - 1:
        return None
    return ts[k + 1] - ts[0]


def response_metrics(samples, target_key="target", actual_key="actual", time_key="t"):
    """Return conservative step-response metrics from a list of dict samples."""
    if len(samples) < 5:
        return {}
    ts = [float(s.get(time_key, i)) for i, s in enumerate(samples)]
    ys = [float(s.get(actual_key, 0.0)) for s in samples]
    rs = [float(s.get(target_key, 0.0)) for s in samples]
    n = len(ys)
    target = rs[-1]
    rmse = math.sqrt(sum((r - y) ** 2 for r, y in zip(rs, ys)) / n)
    if abs(target) < 1e-9:
        return {"rmse": rmse}
    initial = ys[0]
    amp = target - initial
    direction = 1.0 if amp >= 0 else -1.0
    transformed = [(y - initial) * direction for y in ys]
    mag = abs(amp)
    steady_n = _steady_window(ts)
    steady_error = sum(abs(r - y) for r, y in zip(rs[-steady_n:], ys[-steady_n:])) / steady_n
    if mag < MIN_STEP_AMPLITUDE_RATIO * abs(target):
        # 起点已在目标附近：超调/上升/整定无意义，只返回与幅值无关的量并说明原因
        return {"target": target, "steady_error": steady_error, "rmse": rmse, "samples": n,
                "reason": "阶跃幅值过小"}
    peak_idx = max(range(n), key=transformed.__getitem__)
    peak = transformed[peak_idx]
    overshoot = max(0.0, (peak - mag) / max(mag, 1e-9) * 100.0)

    t10 = _first_cross(ts, transformed, 0.1 * mag)
    t90 = _first_cross(ts, transformed, 0.9 * mag)
    rise = (t90 - t10) if t10 is not None and t90 is not None else None
    settling = _settling_time(ts, rs, ys, 0.05 * mag)
    crossings = sum(1 for a, b in zip(ys, ys[1:]) if (a - target) * (b - target) < 0)
    return {
        "target": target,
        "overshoot_pct": overshoot,
        "peak_time_s": ts[peak_idx] - ts[0],
        "rise_time_s": rise,
        "settling_time_s": settling,
        "steady_error": steady_error,
        "rmse": rmse,
        "target_crossings": crossings,
        "samples": n,
    }


def score_speed_metrics(m, weights=None):
    if not m:
        return 1e9
    w = dict(DEFAULT_SCORE_WEIGHTS)
    if weights:
        w.update(weights)
    target = abs(float(m.get("target") or 0.0))
    scale = 100.0 / target if target > 1e-9 else 1.0
    rise = m.get("rise_time_s")
    settling = m.get("settling_time_s")
    return (
        float(m.get("rmse", 0)) * scale * w["rmse_pct"]
        + float(m.get("steady_error", 0)) * scale * w["steady_pct"]
        + float(m.get("overshoot_pct", 0)) * w["overshoot_pct"]
        + float(3.0 if rise is None else rise) * w["rise_s"]
        + float(4.0 if settling is None else settling) * w["settling_s"]
        + float(m.get("target_crossings", 0)) * w["crossings"]
    )
