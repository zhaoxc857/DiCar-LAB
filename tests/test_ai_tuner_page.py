import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from core.bus import DataBus
from core.history_store import HistoryStore
from core.llm_tuner import FakeLlmClient, LlmError
from core.protocol import JsonLineProtocol
from core.sim_plant import SpeedLoop, simulate_step
from core.transport import TransportManager
from ui.ai_tuner import AITunerPage

CONFIG = {
    "vehicle": {"display_name": "t"},
    "speed_lab": {
        "target_command_key": "target_rpm", "target_key": "target_rpm",
        "actual_key": "actual_rpm", "output_key": "motor_pwm",
        "params": {"Kp": "speed_kp", "Ki": "speed_ki", "Kd": "speed_kd"},
    },
}


class AITunerPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._env_key = os.environ.pop("DEEPSEEK_API_KEY", None)
        bus = DataBus()
        self.transport = TransportManager(bus, JsonLineProtocol(bus), CONFIG)
        self.transport.kind = "sim"
        self.transport.connected = True
        self.transport.param_cache.update({"speed_kp": 1.0, "speed_ki": 0.1, "speed_kd": 0.01})
        self.page = AITunerPage(bus, self.transport, CONFIG)
        self.page.store = HistoryStore(Path(self.tmp.name) / "h.db")
        self.page.settings = QSettings(str(Path(self.tmp.name) / "s.ini"), QSettings.IniFormat)
        self.page._refresh_key_label()
        self.page.last_metrics = {"overshoot_pct": 20.0, "rise_time_s": 0.5, "settling_time_s": 1.0,
                                  "steady_error": 1.0, "target_crossings": 4, "target": 500.0, "score": 60.0}
        self.clients = []

    def tearDown(self):
        self.page.timer.stop()
        self.transport.shutdown()
        if self._env_key is not None:
            os.environ["DEEPSEEK_API_KEY"] = self._env_key
        self.tmp.cleanup()

    def _inject(self, reply):
        def factory():
            c = FakeLlmClient(reply)
            self.clients.append(c)
            return c
        self.page._make_llm_client = factory

    def _wait_worker(self, seconds=5.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            w = self.page._llm_worker
            if w is not None and w.isFinished() and self.page.llm_btn.isEnabled():
                self.app.processEvents()
                return
            time.sleep(0.01)
        self.fail("LLM 线程未在超时前完成")

    def test_no_key_uses_local_rules_without_client(self):
        self._inject({"suggestions": []})
        self.page._request_llm()
        self.assertEqual([], self.clients)
        self.assertIn("未配置 DeepSeek Key", self.page.llm_status.text())
        self.assertIn("本地规则", self.page.out.toPlainText())
        self.assertIn("超调/反复过零较明显", self.page.out.toPlainText())
        self.assertEqual(0, self.page.llm_table.rowCount())

    def test_fake_client_filters_unknown_and_marks_clamped(self):
        self.page.settings.setValue("ai/deepseek_api_key", "sk-test1234")
        self.page._refresh_key_label()
        self.assertIn("1234", self.page.key_label.text())
        self._inject({"suggestions": [
            {"key": "speed_kp", "value": 3.0, "reason": "降低振荡"},
            {"key": "nope", "value": 1.0, "reason": "x"},
        ], "risk": "低", "confidence": 0.7})
        self.page._request_llm()
        self._wait_worker()
        self.assertEqual(1, len(self.clients))
        self.assertEqual(1, self.page.llm_table.rowCount())
        self.assertEqual("speed_kp", self.page.llm_table.item(0, 0).text())
        self.assertEqual("1.5", self.page.llm_table.item(0, 2).text())
        self.assertEqual("已裁剪到安全范围", self.page.llm_table.item(0, 4).text())
        self.assertIn("忽略未知参数 nope", self.page.out.toPlainText())
        self.assertNotIn("sk-test1234", self.page.out.toPlainText())
        self.assertTrue(self.page.llm_apply.isEnabled())

    def test_llm_error_falls_back_to_local_rules(self):
        self.page.settings.setValue("ai/deepseek_api_key", "sk-test1234")
        self._inject(LlmError("API Key 无效（HTTP 401）"))
        self.page._request_llm()
        self._wait_worker()
        self.assertIn("HTTP 401", self.page.llm_status.text())
        self.assertIn("回退本地规则", self.page.out.toPlainText())
        self.assertFalse(self.page.llm_apply.isEnabled())

    def test_apply_in_sim_updates_cache_and_history(self):
        self.page.settings.setValue("ai/deepseek_api_key", "sk-test1234")
        self._inject({"suggestions": [{"key": "speed_kp", "value": 1.2, "reason": "略增"}], "risk": "低", "confidence": 0.9})
        self.page._request_llm()
        self._wait_worker()
        self.page._apply_llm()
        self.assertAlmostEqual(1.2, self.transport.param_cache["speed_kp"])
        rows = self.page.store.list("llm_suggestion")
        self.assertEqual(1, len(rows))
        rec = self.page.store.get(rows[0]["id"])
        self.assertEqual({"speed_kp": 1.2}, rec["parameters"])
        self.assertEqual(20.0, rec["metrics"]["before"]["overshoot_pct"])
        self.assertNotIn("sk-test1234", rec["notes"])
        self.assertIn("下一次阶跃分析结果将作为验证记录", self.page.out.toPlainText())
        # 下一次阶跃分析写入验证记录
        self.page.samples.extend(simulate_step(lambda dt: SpeedLoop(dt=dt), {"speed_kp": 1.2, "speed_ki": 0.1, "speed_kd": 0.0}, 500.0, 2.0))
        self.page.running = True
        self.page.started = time.monotonic() - 10.0
        self.page._tick()
        val = self.page.store.list("llm_validation")
        self.assertEqual(1, len(val))
        self.assertIn(f"#{rows[0]['id']}", val[0]["notes"])
        self.assertEqual({"speed_kp": 1.2}, self.page.store.get(val[0]["id"])["parameters"])
        self.assertIsNone(self.page.pending_validation)

    def test_sysid_button(self):
        self.page.samples.clear()
        self.page._sysid()
        self.assertIn("请先做一次阶跃分析", self.page.out.toPlainText())
        self.page.samples.extend(simulate_step(lambda dt: SpeedLoop(dt=dt), {"speed_kp": 0.8, "speed_ki": 0.1, "speed_kd": 0.0}, 500.0, 4.0))
        self.page._sysid()
        text = self.page.out.toPlainText()
        self.assertIn("K=", text)
        self.assertIn("IMC 建议", text)
        self.assertIn("ZN 建议", text)
        self.assertIsNotNone(self.page.last_model)
        self.assertGreater(self.page.last_model["K"], 20.0)
        self.assertLess(self.page.last_model["K"], 40.0)

    # ---------- 生命周期 / 安全 ----------
    def _recording_transport(self):
        sent = []
        self.transport.command = lambda k, v: sent.append(("cmd", k, float(v)))
        self.transport.set_param = lambda k, v: sent.append(("set", k, float(v)))
        return sent

    def test_llm_worker_has_no_page_parent_and_dispose_waits_for_it(self):
        """页面 deleteLater 时 QThread 若以页面为 parent 且仍在运行，Qt 会直接终止进程。"""
        self.page.settings.setValue("ai/deepseek_api_key", "sk-test1234")
        release = threading.Event()

        class SlowClient:
            def suggest(self, ctx):
                release.wait(5.0)
                return {"suggestions": [], "warnings": [], "risk": "", "confidence": 0.0}

        self.page._make_llm_client = lambda: SlowClient()
        self.page._request_llm()
        worker = self.page._llm_worker
        self.assertIsNotNone(worker)
        self.assertIsNone(worker.parent(), "LLM 线程不得挂在页面 parent 下")
        self.assertTrue(self.page.is_busy())
        threading.Timer(0.2, release.set).start()
        t0 = time.monotonic()
        self.page.dispose()
        self.assertGreaterEqual(time.monotonic() - t0, 0.15, "dispose 必须等待线程结束")
        self.assertFalse(worker.isRunning())
        self.assertIsNone(self.page._llm_worker)
        self.assertFalse(self.page.is_busy())
        self.app.processEvents()

    def test_is_busy_and_dispose_zero_target_and_restore_sweep_original(self):
        sent = self._recording_transport()
        self.assertFalse(self.page.is_busy())
        # 阶跃进行中
        self.page._start()
        self.assertTrue(self.page.is_busy())
        self.page.dispose()
        self.assertEqual(("cmd", "target_rpm", 0.0), sent[-1])
        self.assertFalse(self.page.running)
        self.assertFalse(self.page.is_busy())
        # 扫参进行到第二档：Kp=1.2 已下发、目标非零
        sent.clear()
        self.page.timer.start(50)
        self.page.sweep_values.setText("0.8,1.2")
        self.page._sweep_start()
        self.page.sweep_phase = "collect"
        self.page.sweep_idx = 1
        self.page._sweep_next_candidate()
        self.page.sweep_phase = "collect"
        self.assertTrue(self.page.is_busy())
        self.page.dispose()
        self.assertIn(("cmd", "target_rpm", 0.0), sent)
        self.assertEqual(("set", "speed_kp", 1.0), sent[-1], "必须恢复扫参前的原始参数")
        self.assertEqual("idle", self.page.sweep_phase)
        self.assertFalse(self.page.sweep_timer.isActive())
        self.assertFalse(self.page.is_busy())

    def test_connection_lost_resets_sweep_state(self):
        self._recording_transport()
        self.page.sweep_values.setText("0.8,1.2")
        self.page._sweep_start()
        self.assertNotEqual("idle", self.page.sweep_phase)
        self.page.bus.connection.emit(False, "已断开")
        self.assertEqual("idle", self.page.sweep_phase)
        self.assertFalse(self.page.sweep_timer.isActive())
        self.assertFalse(self.page.running)
        self.assertTrue(self.page.sweep_btn.isEnabled())
        self.assertIn("扫参中止", self.page.out.toPlainText())

    def test_request_refused_when_param_cache_incomplete(self):
        """缓存缺项会被当作 0 交给模型：必须先回读并拒绝请求。"""
        self.page.settings.setValue("ai/deepseek_api_key", "sk-test1234")
        self._inject({"suggestions": [{"key": "speed_kp", "value": 1.2}]})
        self.transport.param_cache.clear()
        gets = []
        self.transport.get_param = lambda k: gets.append(k)
        self.page._request_llm()
        self.assertEqual([], self.clients, "缓存缺项时不得发起 LLM 请求")
        self.assertEqual(["speed_kp", "speed_ki", "speed_kd"], gets)
        self.assertIn("请先读取参数", self.page.llm_status.text())
        self.assertIn("参数缓存缺少 speed_kp, speed_ki, speed_kd", self.page.out.toPlainText())

    def test_apply_refused_when_params_changed_or_disconnected(self):
        self.page.settings.setValue("ai/deepseek_api_key", "sk-test1234")
        self._inject({"suggestions": [{"key": "speed_kp", "value": 1.2, "reason": "略增"}], "risk": "低", "confidence": 0.9})
        self.page._request_llm()
        self._wait_worker()
        sent = self._recording_transport()
        # 请求后参数已变化（切车型/重连/他处修改）
        self.transport.param_cache["speed_kp"] = 0.7
        self.page._apply_llm()
        self.assertEqual([], sent)
        self.assertFalse(self.page.llm_apply.isEnabled())
        self.assertIn("参数已变化（speed_kp）", self.page.out.toPlainText())
        # 未连接
        self.transport.param_cache["speed_kp"] = 1.0
        self.transport.connected = False
        self.page._apply_llm()
        self.assertEqual([], sent)
        self.assertIn("尚未连接车辆", self.page.out.toPlainText())


if __name__ == "__main__":
    unittest.main()
