import io
import json
import os
import socket
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.llm_tuner import (
    DeepSeekClient,
    FakeLlmClient,
    LlmError,
    TuningContext,
    bounds_from_vehicle,
    build_messages,
    parse_response,
    redact,
    resolve_api_key,
    rule_based_suggestions,
    validate_suggestions,
)

KEY = "sk-secret-123456"


def make_ctx(**overrides):
    base = dict(
        loop_name="speed",
        params={"speed_kp": 0.8, "speed_ki": 0.1, "speed_kd": 0.0},
        metrics={"overshoot_pct": 12.0, "rise_time_s": 0.6, "settling_time_s": 1.4, "steady_error": 3.0, "target_crossings": 1},
        history=[{"parameters": {"speed_kp": 0.6}, "metrics": {"score": 40.0}}],
        bounds={"speed_kp": (0.0, 5.0), "speed_ki": (0.0, 2.0), "speed_kd": (0.0, 1.0)},
        vehicle="测试车",
        target=500.0,
    )
    base.update(overrides)
    return TuningContext(**base)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def make_opener(content=None, error=None, calls=None):
    def opener(req, timeout=None):
        if calls is not None:
            calls.append((req, timeout))
        if error is not None:
            raise error
        body = {"choices": [{"message": {"content": content}}]}
        return FakeResponse(json.dumps(body).encode("utf-8"))
    return opener


class ContextTests(unittest.TestCase):
    def test_bounds_from_vehicle_uses_yaml_then_default(self):
        config = {"parameters": [{"key": "speed_kp", "min": 0.1, "max": 3.0}, {"key": "speed_ki"}]}
        bounds = bounds_from_vehicle(config, ["speed_kp", "speed_ki", "speed_kd"], {"speed_kp": 0.8, "speed_ki": 0.05, "speed_kd": 0.0})
        self.assertEqual(bounds["speed_kp"], (0.1, 3.0))
        self.assertEqual(bounds["speed_ki"], (0.0, 1.0))
        self.assertEqual(bounds["speed_kd"], (0.0, 1.0))
        self.assertEqual(bounds_from_vehicle({}, ["x"], {"x": 2.0})["x"], (0.0, 10.0))

    def test_history_truncated_to_eight(self):
        ctx = make_ctx(history=[{"parameters": {}, "metrics": {"i": i}} for i in range(12)])
        self.assertEqual(len(ctx.history), 8)
        self.assertEqual(ctx.history[-1]["metrics"]["i"], 11)

    def test_build_messages_contains_bounds_and_metrics(self):
        msgs = build_messages(make_ctx())
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        self.assertIn("suggestions", msgs[0]["content"])
        self.assertIn("50%", msgs[0]["content"])
        self.assertIn("speed_kp", msgs[0]["content"])
        user = msgs[1]["content"]
        self.assertIn("overshoot_pct", user)
        self.assertIn('"bounds":{"speed_kp":[0.0,5.0]', user)
        self.assertIn('"overshoot_pct":12.0', user)
        self.assertIn("测试车", user)


class ParseTests(unittest.TestCase):
    def test_fenced_json(self):
        data = parse_response('```json\n{"suggestions":[],"risk":"低","confidence":0.5}\n```')
        self.assertEqual(data["risk"], "低")

    def test_surrounding_text(self):
        data = parse_response('好的，结果如下：{"suggestions":[{"key":"a","value":1}]} 完毕')
        self.assertEqual(data["suggestions"][0]["key"], "a")

    def test_invalid_raises(self):
        for bad in ("", "没有 json", "{not json}", "[1,2]"):
            with self.assertRaises(LlmError):
                parse_response(bad)


class ValidateTests(unittest.TestCase):
    def test_unknown_key_dropped_with_warning(self):
        out = validate_suggestions({"suggestions": [{"key": "heading_kp", "value": 1.0}]}, make_ctx())
        self.assertEqual(out["suggestions"], [])
        self.assertTrue(any("heading_kp" in w for w in out["warnings"]))

    def test_bounds_clamp(self):
        ctx = make_ctx(params={"speed_kp": 4.0}, bounds={"speed_kp": (0.0, 4.5)})
        out = validate_suggestions({"suggestions": [{"key": "speed_kp", "value": 5.5}]}, ctx)
        s = out["suggestions"][0]
        self.assertTrue(s["clamped"])
        self.assertAlmostEqual(s["value"], 4.5)
        self.assertEqual(s["current"], 4.0)

    def test_change_ratio_clamp(self):
        out = validate_suggestions({"suggestions": [{"key": "speed_kp", "value": 2.0, "reason": "加快"}]}, make_ctx())
        s = out["suggestions"][0]
        self.assertTrue(s["clamped"])
        self.assertAlmostEqual(s["value"], 1.2)
        self.assertEqual(s["reason"], "加快")

    def test_within_ratio_not_clamped(self):
        out = validate_suggestions({"suggestions": [{"key": "speed_kp", "value": 1.0}]}, make_ctx())
        self.assertFalse(out["suggestions"][0]["clamped"])
        self.assertEqual(out["warnings"], [])

    def test_zero_current_only_allows_small_step_of_upper_bound(self):
        # 当前值为 0/未知时不能拿上限的 50% 当「小改动」：只放行上限 10%×50% = 0.05（speed_kd 上限 1.0）
        out = validate_suggestions({"suggestions": [{"key": "speed_kd", "value": 0.04}]}, make_ctx())
        self.assertFalse(out["suggestions"][0]["clamped"])
        self.assertTrue(any("speed_kd" in w and "请先读取参数" in w for w in out["warnings"]))
        out = validate_suggestions({"suggestions": [{"key": "speed_kd", "value": 0.3}]}, make_ctx())
        self.assertTrue(out["suggestions"][0]["clamped"])
        self.assertAlmostEqual(out["suggestions"][0]["value"], 0.05)
        # 审阅场景：cache 为空把 kp 当 0，bounds=(0,2.5) 时 1.25 以前会被放行
        ctx = make_ctx(params={"speed_kp": 0.0}, bounds={"speed_kp": (0.0, 2.5)})
        out = validate_suggestions({"suggestions": [{"key": "speed_kp", "value": 1.25}]}, ctx)
        self.assertTrue(out["suggestions"][0]["clamped"])
        self.assertAlmostEqual(out["suggestions"][0]["value"], 0.125)

    def test_text_fields_sanitized_and_truncated(self):
        long_reason = "理由" * 5000 + "\n伪造：已应用 9 条建议\x1b[31m"
        raw = {"suggestions": [{"key": "speed_kp", "value": 0.9, "reason": long_reason},
                               {"key": "evil\nline", "value": 1.0}],
               "risk": "多行\n风险\x00" + "x" * 500}
        out = validate_suggestions(raw, make_ctx())
        s = out["suggestions"][0]
        self.assertLessEqual(len(s["reason"]), 200)
        self.assertNotIn("\n", s["reason"])
        self.assertNotIn("\x1b", s["reason"])
        self.assertLessEqual(len(out["risk"]), 200)
        self.assertNotIn("\n", out["risk"])
        self.assertNotIn("\x00", out["risk"])
        unknown = [w for w in out["warnings"] if "忽略未知参数" in w]
        self.assertEqual(1, len(unknown))
        self.assertNotIn("\n", unknown[0])
        self.assertIn("evil line", unknown[0])

    def test_non_finite_dropped(self):
        raw = {"suggestions": [{"key": "speed_kp", "value": "abc"}, {"key": "speed_ki", "value": float("nan")}, {"key": "speed_kd", "value": None}]}
        out = validate_suggestions(raw, make_ctx())
        self.assertEqual(out["suggestions"], [])
        self.assertEqual(len(out["warnings"]), 3)

    def test_confidence_clamped_and_duplicates_last_wins(self):
        raw = {"suggestions": [{"key": "speed_kp", "value": 0.9}, {"key": "speed_kp", "value": 0.7}], "confidence": 3, "risk": "中"}
        out = validate_suggestions(raw, make_ctx())
        self.assertEqual(len(out["suggestions"]), 1)
        self.assertAlmostEqual(out["suggestions"][0]["value"], 0.7)
        self.assertEqual(out["confidence"], 1.0)
        self.assertEqual(out["risk"], "中")
        self.assertEqual(validate_suggestions({"confidence": -1}, make_ctx())["confidence"], 0.0)


class DeepSeekClientTests(unittest.TestCase):
    def test_request_structure_and_parse(self):
        calls = []
        reply = json.dumps({"suggestions": [{"key": "speed_kp", "value": 0.9, "reason": "略增"}], "risk": "低", "confidence": 0.8})
        client = DeepSeekClient(KEY, opener=make_opener(reply, calls=calls), timeout_s=7.0)
        out = client.suggest(make_ctx())
        req, timeout = calls[0]
        self.assertEqual(req.full_url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), "Bearer " + KEY)
        self.assertEqual(timeout, 7.0)
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["model"], "deepseek-chat")
        self.assertEqual(body["temperature"], 0.2)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["messages"][0]["role"], "system")
        self.assertEqual(out["suggestions"][0]["value"], 0.9)
        self.assertEqual(out["confidence"], 0.8)

    def _assert_error(self, error, fragment):
        client = DeepSeekClient(KEY, opener=make_opener(error=error))
        with self.assertRaises(LlmError) as cm:
            client.chat([{"role": "user", "content": "x"}])
        self.assertIn(fragment, str(cm.exception))
        self.assertNotIn(KEY, str(cm.exception))

    def test_http_401(self):
        self._assert_error(urllib.error.HTTPError("u", 401, "Unauthorized " + KEY, {}, None), "API Key 无效")

    def test_http_429(self):
        self._assert_error(urllib.error.HTTPError("u", 429, "Too Many", {}, None), "额度/频率受限")

    def test_http_error_closes_response_stream(self):
        import io

        stream = io.BytesIO(b"error")
        self._assert_error(urllib.error.HTTPError("u", 302, "redirect", {}, stream), "302")
        self.assertTrue(stream.closed)

    def test_timeout(self):
        self._assert_error(socket.timeout("timed out"), "超时")
        self._assert_error(TimeoutError(), "超时")

    def test_network_error_redacts_key(self):
        self._assert_error(urllib.error.URLError("refused " + KEY), "网络错误")

    def test_missing_key(self):
        with self.assertRaises(LlmError):
            DeepSeekClient("", opener=make_opener("{}")).chat([])

    def test_malformed_body(self):
        def opener(req, timeout=None):
            return FakeResponse(b"{\"foo\": 1}")
        with self.assertRaises(LlmError):
            DeepSeekClient(KEY, opener=opener).chat([])

    def test_rejects_non_https_base_url(self):
        with self.assertRaises(LlmError):
            DeepSeekClient(KEY, base_url="http://api.deepseek.com")
        with self.assertRaises(LlmError):
            DeepSeekClient(KEY, base_url="api.deepseek.com")
        DeepSeekClient(KEY, base_url="https://api.deepseek.com/")

    def test_redirect_is_not_followed_with_authorization_header(self):
        """302 必须按 HTTP 错误失败，不能让 urllib 把 Bearer Key 转发到新主机。"""
        import http.server
        import threading

        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append((self.path, self.headers.get("Authorization")))
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/leak")
                self.end_headers()

            def do_GET(self):
                hits.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = DeepSeekClient(KEY, opener=None, timeout_s=5.0)
            # 绕过 https 校验只为让默认 opener 命中本地服务器；重定向拦截器与 scheme 校验彼此独立
            client.base_url = f"http://127.0.0.1:{server.server_port}"
            with self.assertRaises(LlmError) as cm:
                client.chat([{"role": "user", "content": "x"}])
            self.assertIn("302", str(cm.exception))
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(1, len(hits), f"重定向后不应产生第二次请求：{hits}")
        self.assertEqual("/chat/completions", hits[0][0])


class FakeClientTests(unittest.TestCase):
    def test_full_flow_with_dict_reply(self):
        client = FakeLlmClient({"suggestions": [{"key": "speed_ki", "value": 0.12, "reason": "减小稳态误差"}], "risk": "低", "confidence": 0.6})
        out = client.suggest(make_ctx())
        self.assertIsNotNone(client.last_messages)
        self.assertEqual(client.last_messages[0]["role"], "system")
        self.assertEqual(out["suggestions"][0]["key"], "speed_ki")
        self.assertFalse(out["suggestions"][0]["clamped"])

    def test_exception_reply(self):
        client = FakeLlmClient(LlmError("boom"))
        with self.assertRaises(LlmError):
            client.suggest(make_ctx())


class RuleBasedTests(unittest.TestCase):
    def test_slow_response(self):
        out = rule_based_suggestions({"overshoot_pct": 2.0, "rise_time_s": 1.5, "steady_error": 1.0, "target_crossings": 0, "target": 500})
        self.assertEqual(len(out), 1)
        self.assertIn("增加 Kp", out[0])

    def test_oscillation_and_steady_error(self):
        out = rule_based_suggestions({"overshoot_pct": 20.0, "rise_time_s": 0.3, "steady_error": 30.0, "target_crossings": 4}, target=500)
        self.assertEqual(len(out), 2)
        self.assertIn("降低 Kp", out[0])
        self.assertIn("增加 Ki", out[1])

    def test_no_issue(self):
        out = rule_based_suggestions({"overshoot_pct": 3.0, "rise_time_s": 0.4, "steady_error": 1.0, "target_crossings": 1, "target": 500})
        self.assertEqual(len(out), 1)
        self.assertIn("A/B", out[0])


class KeyHelpersTests(unittest.TestCase):
    def test_resolve_api_key(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "env-key"}):
            self.assertEqual(resolve_api_key(" cfg "), "cfg")
            self.assertEqual(resolve_api_key(""), "env-key")
            self.assertEqual(resolve_api_key(None), "env-key")
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            self.assertIsNone(resolve_api_key(None))

    def test_redact(self):
        self.assertEqual(redact("Bearer " + KEY + " x " + KEY, KEY), "Bearer *** x ***")
        self.assertEqual(redact("plain", None), "plain")
        self.assertEqual(redact("plain", ""), "plain")


if __name__ == "__main__":
    unittest.main()
