import os
import json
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
            # Drain discovery before FIN. Closing with unread data triggers RST on Windows.
            server.conn.settimeout(2)
            with server.conn.makefile("rb") as incoming:
                self.assertEqual({"type": "HELLO", "version": "1.4", "compact": False},
                                 json.loads(incoming.readline()))
            server.close_client()
            deadline = time.monotonic() + 3.0
            while transport.connected and time.monotonic() < deadline:
                transport._poll()
                time.sleep(0.02)
            self.assertFalse(transport.connected)
            self.assertIsNone(transport.sock)
            self.assertFalse(messages[-1][0])
            self.assertIn("对端", messages[-1][1])
            # 断开事件只发一次，且带真实原因（不是先「已断开」再「对端已关闭」）
            downs = [m for m in messages if not m[0]]
            self.assertEqual(1, len(downs), downs)
        finally:
            transport.shutdown()
            server.close()

    def _fake_socket_transport(self, sock):
        transport = self._make_transport()
        messages = []
        errors = []
        transport.bus.connection.connect(lambda ok, text: messages.append((ok, text)))
        transport.bus.event.connect(lambda name, payload: errors.append((name, payload)))
        transport.kind = "tcp"
        transport.connected = True
        transport.sock = sock
        return transport, messages, errors

    def test_recv_connection_reset_marks_disconnected(self):
        class ResetSock:
            closed = False

            def recv(self, n):
                raise ConnectionResetError(10054, "远程主机强迫关闭了一个现有的连接")

            def close(self):
                self.closed = True

        sock = ResetSock()
        transport, messages, errors = self._fake_socket_transport(sock)
        try:
            for _ in range(3):
                transport._poll()
            self.assertFalse(transport.connected)
            self.assertIsNone(transport.sock)
            self.assertTrue(sock.closed)
            downs = [m for m in messages if not m[0]]
            self.assertEqual(1, len(downs), downs)
            self.assertIn("TCP 连接异常", downs[0][1])
            self.assertEqual([], [e for e in errors if e[0] == "transport_error"])
        finally:
            transport.shutdown()

    def test_sendall_os_error_marks_disconnected(self):
        class BrokenSock:
            def sendall(self, data):
                raise BrokenPipeError(32, "Broken pipe")

            def close(self):
                pass

        transport, messages, _ = self._fake_socket_transport(BrokenSock())
        tx_errors = []
        transport.bus.tx_error.connect(tx_errors.append)
        try:
            transport.send_obj({"type": "CMD", "key": "emergency_stop", "value": 1})
            self.assertFalse(transport.connected)
            self.assertEqual(1, len(tx_errors))
            self.assertEqual([(False, "TCP 连接异常: [Errno 32] Broken pipe")], messages)
        finally:
            transport.shutdown()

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
