import os
import json
import sys
import time
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from PySide6.QtWidgets import QApplication

from core.bus import DataBus
from core.protocol import JsonLineProtocol
from core.transport import TransportManager


class TransportParamStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_transport(self):
        bus = DataBus()
        protocol = JsonLineProtocol(bus)
        return TransportManager(bus, protocol, {"vehicle": {"display_name": "t"}})

    def test_latest_set_survives_pending_write_and_wrong_or_stale_ack(self):
        link = self._make_transport()
        self.addCleanup(link.shutdown)
        link.kind = "serial"
        link.connected = True
        sent = []
        link.bus.tx_text.connect(lambda raw: sent.append(json.loads(raw)))
        link.set_param("kp", 2)
        link.set_param("kp", 3)
        link.set_param("kp", 4)
        link.protocol.feed(b'{"type":"ACK","key":"kp","seq":0,"value":-1}\n')
        self.assertEqual(4, link.param_cache["kp"])
        link.protocol.feed(b'{"type":"ACK","key":"ki","seq":1,"value":2}\n')
        self.assertEqual(1, len(sent))
        self.assertNotIn("ki", link.param_cache)
        link.protocol.feed(b'{"type":"ACK","key":"kp","seq":1,"value":2}\n')
        self.assertEqual([2, 4], [row["value"] for row in sent])
        link.protocol.feed(b'{"type":"ACK","key":"kp","seq":2,"value":4}\n')
        self.assertEqual(4, link.param_cache["kp"])
        self.assertIsNone(link._param_inflight)

    def test_invalid_or_rejected_readback_is_never_a_confirmation(self):
        link = self._make_transport()
        self.addCleanup(link.shutdown)
        link.kind = "serial"
        link.connected = True
        events = []
        link.bus.parameter_sync.connect(events.append)
        link.get_param("kp")
        for data in ({"value": "NaN"}, {"value": 2, "ok": "false"}, {"value": None}, {"value": "oops"}):
            ack = {"type": "ACK", "key": "kp", "seq": 1, **data}
            link.protocol.feed((json.dumps(ack) + "\n").encode())
        self.assertNotIn("kp", link.param_cache)
        self.assertNotIn("acked", [event["state"] for event in events])
        self.assertEqual("deferred", events[-1]["state"])

    def test_synchronous_simulator_progress_finishes_and_resets_on_disconnect(self):
        from ui.parameters import ParametersPage
        link = self._make_transport()
        self.addCleanup(link.shutdown)
        cfg = {"parameters": [{"key": "speed_kp"}, {"key": "speed_ki"}]}
        page = ParametersPage(link.bus, link, cfg)
        self.addCleanup(page.close)
        link.connect_sim()
        page._read_all()
        self.assertIn("已确认", page.table.item(0, 3).text())
        self.assertIn("2/2", page.progress.text())
        self.assertAlmostEqual(0.85, float(page.table.item(0, 2).text()))
        page.table.setCurrentCell(0, 2)
        page.table.item(0, 2).setText("1.2")
        page._send_selected()
        self.assertIn("已确认", page.table.item(0, 3).text())
        self.assertEqual(1.2, link.sim["params"]["speed_kp"])
        link.disconnect()
        self.assertIn("0/2", page.progress.text())

    def _fill_queues(self, transport):
        # 仿真器会同步 ACK，先压住退避时间让 SET/GET 停留在队列里
        transport._param_backoff_until = time.monotonic() + 100.0
        transport.set_param("speed_kp", 1.5)
        transport.set_param("speed_ki", 0.2)
        transport.set_param("heading_kp", 3.0)
        transport.get_param("yaw_rate_kp")
        transport.get_param("custom_kp")
        self.assertTrue(transport._param_set_pending)
        self.assertTrue(transport._param_set_order)
        self.assertTrue(transport._param_get_pending)
        self.assertTrue(transport._param_get_set)
        self.assertTrue(transport.param_cache)

    def _assert_clean(self, transport):
        self.assertEqual({}, transport.param_cache)
        self.assertEqual({}, transport._param_set_pending)
        self.assertEqual(0, len(transport._param_set_order))
        self.assertEqual(0, len(transport._param_get_pending))
        self.assertEqual(set(), transport._param_get_set)
        self.assertIsNone(transport._param_inflight)
        self.assertEqual(0.0, transport._param_backoff_until)

    def test_disconnect_clears_param_queues_and_cache(self):
        transport = self._make_transport()
        transport.connect_sim()
        self._fill_queues(transport)
        transport.disconnect()
        self._assert_clean(transport)
        transport.shutdown()

    def test_reconnect_after_reset_does_not_resend_old_sets(self):
        transport = self._make_transport()
        transport.connect_sim()
        self._fill_queues(transport)
        transport.reset_param_state()
        self._assert_clean(transport)
        sending = []
        transport.bus.parameter_sync.connect(
            lambda ev: sending.append(ev) if ev.get("state") == "sending" else None
        )
        transport.connect_sim()
        transport._poll()
        self.assertEqual([], sending, "重置后重新连接不应重发旧的 SET/GET")
        transport.shutdown()

    def test_offline_queued_params_are_flushed_on_connect(self):
        """离线时 set_param 进缓冲区（UI 提示「已进入参数发送缓冲区」），连接后必须自动下发，不能被 connect_* 内部的 disconnect() 静默丢弃。"""
        transport = self._make_transport()
        events = []
        transport.bus.parameter_sync.connect(events.append)
        self.assertFalse(transport.connected)
        transport.set_param("speed_kp", 1.5)
        self.assertEqual({"speed_kp": 1.5}, transport._param_set_pending)
        self.assertEqual("queued", events[-1]["state"])
        transport.connect_sim()
        transport._poll()
        self.assertEqual(1.5, transport.sim["params"]["speed_kp"])
        self.assertEqual(1.5, transport.param_cache["speed_kp"])
        self.assertEqual({}, transport._param_set_pending)
        self.assertIn("acked", [e["state"] for e in events])
        transport.shutdown()

    def test_disconnect_when_not_connected_keeps_queues(self):
        transport = self._make_transport()
        transport.set_param("speed_kp", 1.5)
        transport.disconnect()
        self.assertEqual({"speed_kp": 1.5}, transport._param_set_pending)
        self.assertEqual({"speed_kp": 1.5}, transport.param_cache)
        transport.shutdown()


if __name__ == "__main__":
    unittest.main()
