import json
import os
import sys
import unittest
import urllib.request
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.telemetry_server import TelemetryServer


class TelemetryServerTests(unittest.TestCase):
    def setUp(self):
        self.server = TelemetryServer(port=18899)
        self.addCleanup(self.server.stop)

    def _get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:18899{path}", timeout=3) as resp:
            return resp.status, resp.read().decode("utf-8")

    def test_serves_html_and_health(self):
        self.server.start()
        status, body = self._get("/")
        self.assertEqual(200, status)
        self.assertIn("DiCAR LAB", body)
        self.assertIn("EventSource", body)
        status, body = self._get("/health")
        self.assertEqual(200, status)
        self.assertEqual("ok", body)

    def test_publish_updates_history_and_snapshot_is_valid_json(self):
        self.server.start()
        self.server.state.publish({"battery": 12.0, "speed": 1.5, "name": "忽略非数值"})
        history = self.server.state.history_snapshot()
        self.assertEqual(1, len(history))
        snapshot = history[0]
        self.assertEqual({"battery": 12.0, "speed": 1.5}, snapshot["data"])
        json.dumps(snapshot)  # 必须可序列化给 SSE 客户端

    def test_stop_closes_server(self):
        self.assertFalse(self.server.running)
        self.server.start()
        self.assertTrue(self.server.running)
        self.server.stop()
        self.assertFalse(self.server.running)

    def test_local_urls_use_configured_port(self):
        urls = TelemetryServer.local_urls(12345)
        self.assertTrue(all(url.endswith(":12345/") for url in urls))

    def test_events_stream_delivers_published_data(self):
        """真实 HTTP /events 连接必须在 publish 后收到 data 帧。

        这是 P1-1 的回归防线：旧实现对 deque 调用不存在的 get(timeout)/
        put_nowait，浏览器客户端永远收不到增量遥测。
        """
        import threading
        import time

        self.server.start()
        received = []

        def _read_stream():
            with urllib.request.urlopen(
                "http://127.0.0.1:18899/events", timeout=8
            ) as resp:
                for raw in resp:
                    if raw.startswith(b"data: "):
                        received.append(json.loads(raw[6:].decode("utf-8")))
                        if len(received) >= 1:
                            break

        reader = threading.Thread(target=_read_stream, daemon=True)
        reader.start()
        # 等服务线程已进入 SSE 阻塞读循环（register_client 生效）
        deadline = time.monotonic() + 5.0
        while self.server.state.client_count < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertGreaterEqual(self.server.state.client_count, 1)
        self.server.state.publish({"battery": 12.3, "speed": 2.1, "tag": "x"})
        reader.join(timeout=8)
        self.assertFalse(reader.is_alive(), "publish 后 SSE 流应立即返回 data 帧")
        self.assertEqual(1, len(received))
        self.assertEqual({"battery": 12.3, "speed": 2.1}, received[0]["data"])

    def test_slow_client_drops_frames_without_blocking_publish(self):
        """满队列客户端丢帧不阻塞 publish（实时性优先）。"""
        import queue as _queue

        self.server.start()
        client = self.server.state.register_client()
        self.addCleanup(lambda: self.server.state.remove_client(client))
        # 填满有界队列
        for _ in range(client.maxsize):
            client.put_nowait({"t": 0.0, "data": {}})
        # publish 必须正常返回（不被慢客户端拖住）
        self.server.state.publish({"battery": 11.8})
        self.assertEqual(1, len(self.server.state.history_snapshot()))
        # 队列保持有界
        self.assertEqual(client.maxsize, client.qsize())

    def test_disconnect_removes_client(self):
        self.server.start()
        q = self.server.state.register_client()
        self.assertEqual(1, self.server.state.client_count)
        self.server.state.remove_client(q)
        self.assertEqual(0, self.server.state.client_count)


if __name__ == "__main__":
    unittest.main()
