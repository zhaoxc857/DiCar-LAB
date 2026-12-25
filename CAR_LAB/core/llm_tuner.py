"""DeepSeek 调参助手核心：上下文构造、提示词、响应校验与 HTTP 客户端（纯标准库）。"""

from __future__ import annotations

import json
import math
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

MAX_HISTORY = 8
MAX_TEXT_LEN = 200
ZERO_CURRENT_STEP_RATIO = 0.1   # 当前值为 0/未知时，单次改动基准改为范围上限的 10%（再乘 50%）
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
METRIC_LEGEND = (
    "overshoot_pct=超调百分比, rise_time_s=上升时间(秒), "
    "settling_time_s=进入±5%误差带的时间(秒), steady_error=稳态误差, "
    "target_crossings=响应穿越目标值次数(越多越振荡)"
)


class LlmError(Exception):
    """LLM 调用或解析失败，异常信息保证不含 API Key。"""


@dataclass
class TuningContext:
    loop_name: str
    params: dict
    metrics: dict
    history: list = field(default_factory=list)
    bounds: dict = field(default_factory=dict)
    vehicle: str = ""
    model: dict | None = None
    target: float = 0.0
    notes: str = ""

    def __post_init__(self):
        self.params = {str(k): float(v) for k, v in dict(self.params or {}).items()}
        self.metrics = dict(self.metrics or {})
        self.history = list(self.history or [])[-MAX_HISTORY:]
        self.bounds = {str(k): (float(lo), float(hi)) for k, (lo, hi) in dict(self.bounds or {}).items()}
        for key, cur in self.params.items():
            self.bounds.setdefault(key, _default_bound(cur))

    def to_payload(self) -> dict:
        payload = {
            "loop": self.loop_name,
            "vehicle": self.vehicle,
            "target": self.target,
            "params": self.params,
            "bounds": {k: list(v) for k, v in self.bounds.items()},
            "metrics": self.metrics,
            "history": self.history,
        }
        if self.model:
            payload["model"] = self.model
        if self.notes:
            payload["notes"] = self.notes
        return payload


def _default_bound(current) -> tuple:
    try:
        cur = abs(float(current))
    except (TypeError, ValueError):
        cur = 0.0
    return (0.0, max(5.0 * cur, 1.0))


def bounds_from_vehicle(config: dict, keys: list, current: dict) -> dict:
    """从车型 YAML 的 parameters 列表取 min/max，缺失时按当前值推导默认范围。"""
    spec = {}
    for item in (config or {}).get("parameters", []) or []:
        if isinstance(item, dict) and "key" in item:
            spec[str(item["key"])] = item
    bounds = {}
    for key in keys:
        item = spec.get(key, {})
        default = _default_bound((current or {}).get(key, 0.0))
        lo = item.get("min", default[0])
        hi = item.get("max", default[1])
        try:
            lo, hi = float(lo), float(hi)
        except (TypeError, ValueError):
            lo, hi = default
        if hi < lo:
            lo, hi = hi, lo
        bounds[key] = (lo, hi)
    return bounds


def build_messages(ctx: TuningContext) -> list:
    keys = ", ".join(ctx.params.keys())
    system = (
        "你是小车 PID 调参助手。根据给定的控制环参数、阶跃响应指标、历史尝试和参数范围，"
        "给出下一轮参数建议。要求：\n"
        "1. 只输出一个 JSON 对象，不要输出其它文字或 Markdown 围栏，格式："
        '{"suggestions":[{"key":"参数名","value":数值,"reason":"中文一句话理由"}],'
        '"risk":"风险说明","confidence":0到1之间的小数}\n'
        f"2. 只允许修改这些参数：{keys}；不得给出其它 key。\n"
        "3. 每个 value 必须落在 bounds 给出的 [min, max] 范围内。\n"
        "4. 单个参数单次改动幅度不超过当前值的 50%。\n"
        "5. 理由用中文一句话说明。"
    )
    user = "指标含义：" + METRIC_LEGEND + "\n上下文：" + json.dumps(
        ctx.to_payload(), ensure_ascii=False, separators=(",", ":"), default=str
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_response(text) -> dict:
    """容错解析模型输出：去围栏、截取首个 { 到最后一个 }。"""
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise LlmError("响应不是有效 JSON")
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError as exc:
        raise LlmError("响应不是有效 JSON") from exc
    if not isinstance(data, dict):
        raise LlmError("响应不是有效 JSON")
    return data


def _finite(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def clean_text(value, limit: int = MAX_TEXT_LEN) -> str:
    """模型输出的自由文本进 UI/档案前：去控制字符（含换行）并截断。"""
    return _CONTROL_CHARS.sub(" ", str(value or ""))[:limit]


def validate_suggestions(raw: dict, ctx: TuningContext, max_change_ratio: float = 0.5) -> dict:
    warnings = []
    picked = {}
    for item in (raw or {}).get("suggestions", []) or []:
        if not isinstance(item, dict):
            warnings.append("忽略非对象建议项")
            continue
        key = clean_text(item.get("key", ""))
        if key not in ctx.params:
            warnings.append(f"忽略未知参数 {key or '(空)'}")
            continue
        value = _finite(item.get("value"))
        if value is None:
            warnings.append(f"忽略 {key}：数值无效")
            continue
        picked[key] = (value, clean_text(item.get("reason", "")))
    suggestions = []
    for key, (value, reason) in picked.items():
        cur = ctx.params[key]
        lo, hi = ctx.bounds.get(key, _default_bound(cur))
        clamped = False
        if abs(cur) > 1e-6:
            limit = max_change_ratio * abs(cur)
        else:
            # 当前值未知/为 0 时不能拿上限的 50% 当「小改动」：只允许上限 10% 的一小步，并提示人工确认
            limit = max_change_ratio * ZERO_CURRENT_STEP_RATIO * abs(hi)
            warnings.append(f"{key} 当前值为 0 或未读取，建议仅作参考，请先读取参数再应用")
        low_change, high_change = cur - limit, cur + limit
        if value < low_change or value > high_change:
            value = min(max(value, low_change), high_change)
            clamped = True
            warnings.append(f"{key} 改动幅度超过 {max_change_ratio:.0%}，已裁剪")
        if value < lo or value > hi:
            value = min(max(value, lo), hi)
            clamped = True
            warnings.append(f"{key} 超出范围 [{lo:g}, {hi:g}]，已裁剪")
        suggestions.append({"key": key, "value": value, "reason": reason, "clamped": clamped, "current": cur})
    confidence = _finite((raw or {}).get("confidence", 0.0))
    confidence = 0.0 if confidence is None else min(max(confidence, 0.0), 1.0)
    return {
        "suggestions": suggestions,
        "warnings": warnings,
        "risk": clean_text((raw or {}).get("risk", "")),
        "confidence": confidence,
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """任何 3xx 都按错误处理：urllib 默认会把 Authorization 头转发到重定向目标（含跨主机/降级 http）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"拒绝跟随重定向 ({msg})", headers, fp)


class DeepSeekClient:
    def __init__(self, api_key: str, base_url: str = "https://api.deepseek.com", model: str = "deepseek-chat",
                 timeout_s: float = 30.0, opener=None):
        self.api_key = str(api_key or "")
        self.base_url = str(base_url).rstrip("/")
        if urllib.parse.urlsplit(self.base_url).scheme != "https":
            raise LlmError("base_url 必须使用 https")
        self.model = model
        self.timeout_s = float(timeout_s)
        self.opener = opener or urllib.request.build_opener(_NoRedirect()).open

    def chat(self, messages: list) -> str:
        if not self.api_key:
            raise LlmError("未配置 API Key")
        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.api_key},
        )
        try:
            with self.opener(req, timeout=self.timeout_s) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as exc:
            exc.close()
            raise LlmError(self._http_message(exc.code)) from None
        except (socket.timeout, TimeoutError):
            raise LlmError(f"请求超时（{self.timeout_s:g}s）") from None
        except urllib.error.URLError as exc:
            raise LlmError("网络错误：" + redact(str(exc.reason), self.api_key)) from None
        except OSError as exc:
            raise LlmError("网络错误：" + redact(str(exc), self.api_key)) from None
        try:
            data = json.loads(payload.decode("utf-8"))
            return str(data["choices"][0]["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError):
            raise LlmError("响应结构异常") from None

    @staticmethod
    def _http_message(code: int) -> str:
        if code == 401:
            return "API Key 无效（HTTP 401）"
        if code == 429:
            return "额度/频率受限（HTTP 429）"
        return f"服务返回 HTTP {code}"

    def suggest(self, ctx: TuningContext) -> dict:
        return validate_suggestions(parse_response(self.chat(build_messages(ctx))), ctx)


class FakeLlmClient:
    """离线假客户端：reply 可为字符串、dict 或要抛出的异常。"""

    def __init__(self, reply):
        self.reply = reply
        self.last_messages = None

    def chat(self, messages: list) -> str:
        self.last_messages = messages
        if isinstance(self.reply, Exception):
            raise self.reply
        if isinstance(self.reply, dict):
            return json.dumps(self.reply, ensure_ascii=False)
        return str(self.reply)

    def suggest(self, ctx: TuningContext) -> dict:
        return validate_suggestions(parse_response(self.chat(build_messages(ctx))), ctx)


def rule_based_suggestions(metrics: dict, target: float | None = None) -> list:
    m = metrics or {}
    suggestions = []
    ov = float(m.get("overshoot_pct", 0))
    rise = m.get("rise_time_s")
    steady = float(m.get("steady_error", 0))
    cross = int(m.get("target_crossings", 0))
    tgt = float(m.get("target", 0)) if target is None else float(target)
    if rise is not None and rise > 1.0 and ov < 8:
        suggestions.append("响应偏慢且超调不大：可以小幅增加 Kp（例如 +5%~10%）后复测。")
    if ov > 15 or cross >= 3:
        suggestions.append("超调/反复过零较明显：优先降低 Kp；若已有 D 项，可小幅增加 Kd 并注意噪声。")
    if steady > max(abs(tgt) * 0.03, 5):
        suggestions.append("稳态误差较大：在输出未饱和的前提下，小幅增加 Ki，并注意积分饱和。")
    if not suggestions:
        suggestions.append("当前响应没有明显单一问题。建议保存本次结果，再用小步长改一个参数后进行 A/B 对比。")
    return suggestions


def resolve_api_key(settings_value: str | None) -> str | None:
    value = str(settings_value or "").strip()
    if value:
        return value
    env = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    return env or None


def redact(text: str, key: str | None) -> str:
    text = str(text or "")
    if key:
        text = text.replace(key, "***")
    return text
