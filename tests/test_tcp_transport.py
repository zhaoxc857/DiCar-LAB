import os
import socket
import sys
import threading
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


class _LoopbackServer:
    """本机回环 TCP 服务器：accept 一个连接后等待测试关闭它。"""

    def __init__(self):
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.listener.settimeout(5.0)
        self.port = self.listener.getsockname()[1]
        self.conn = None
        self.accepted = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self.conn, _ = self.listener.accept()
        except Exception:
            pass
        self.accepted.set()

    def close_client(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def close(self):
        self.close_client()
        try:
            self.listener.close()
        except Exception:
            pass
        self.thread.join(1.0)


class TcpTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_transport(self):
        bus = DataBus()
        protocol = JsonLineProtocol(bus)
        return TransportManager(bus, protocol, {"vehicle": {"display_name": "t"}})

    def test_peer_close_marks_disconnected(self):
        server = _LoopbackServer()
        transport = self._make_transport()
        messages = []
        transport.bus.connection.connect(lambda ok, text: messages.append((ok, text)))
        try:
            transport.connect_tcp("127.0.0.1", server.port)
            self.assertTrue(server.accepted.wait(5.0))
            self.assertTrue(transport.connected)
            server.close_client()
            deadline = time.monotonic() + 3.0
            while transport.connected and time.monotonic() < deadline:
                transport._poll()
                time.sleep(0.02)
            self.assertFalse(transport.connected)
            self.assertIsNone(transport.sock)
            self.assertFalse(messages[-1][0])
            self.assertIn("对端", messages[-1][1])
        finally:
            transport.shutdown()
            server.close()

    def test_send_blocking_error_reports_tx_error_without_raising(self):
        class BlockingSock:
            def sendall(self, data):
                raise BlockingIOError("would block")

            def close(self):
                pass

        transport = self._make_transport()
        errors = []
        transport.bus.tx_error.connect(errors.append)
        transport.kind = "tcp"
        transport.connected = True
        transport.sock = BlockingSock()
        try:
            transport.send_obj({"type": "CMD", "key": "x", "value": 1})
            self.assertEqual(1, len(errors))
            self.assertIn("TCP 发送失败", errors[0])
            self.assertTrue(transport.connected)
        finally:
            transport.shutdown()


if __name__ == "__main__":
    unittest.main()
