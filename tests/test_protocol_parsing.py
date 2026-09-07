"""协议解析健壮性测试（P1-3 回归防线）。

覆盖：非对象 JSON（list/str/数字）不抛异常；超长帧丢弃并重同步；
跨块 UTF-8 完整解析；单帧超上限直接丢弃；坏行后协议继续工作。
"""

import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from core.bus import DataBus
from core.protocol import JsonLineProtocol, MAX_FRAME_BYTES


class ProtocolParsingTests(unittest.TestCase):
    def setUp(self):
        self.bus = DataBus()
        self.protocol = JsonLineProtocol(self.bus)
        self.events = []
        self.telemetry = []
        self.acks = []
        self.bus.event.connect(self._on_event)
        self.bus.telemetry.connect(self._on_telemetry)
        self.bus.ack.connect(self._on_ack)

    def _on_event(self, typ, data):
        self.events.append((typ, data))

    def _on_telemetry(self, data):
        self.telemetry.append(data)

    def _on_ack(self, key, value):
        self.acks.append((key, value))

    def _protocol_errors(self):
        return [d for typ, d in self.events if typ == "protocol_error"]

    # -- 非对象 JSON ----------------------------------------------------

    def test_non_object_json_does_not_crash_and_reports_error(self):
        for blob in (b"[1, 2, 3]\n", b'"just a string"\n', b"42\n", b"null\n"):
            self.protocol.feed(blob)
        self.assertEqual(4, len(self._protocol_errors()))
        # 协议循环未被中断：后续合法帧仍能处理
        self.protocol.feed(b'{"type":"TEL","data":{"battery":12.0}}\n')
        self.assertEqual(1, len(self.telemetry))
        self.assertEqual(4, len(self._protocol_errors()))

    def test_array_telemetry_data_is_rejected_not_crashed(self):
        # data 非 dict 的 TEL 帧：顶层是 dict（合法），data 是数组 → 丢弃，不发遥测
        self.protocol.feed(b'{"type":"TEL","data":[1,2,3]}\n')
        self.assertEqual(0, len(self.telemetry))
        self.assertEqual(0, len(self._protocol_errors()), "data 字段非 dict 属静默忽略")

    # -- 超长帧 ---------------------------------------------------------

    def test_oversize_line_is_dropped_and_resyncs(self):
        junk = b"x" * (MAX_FRAME_BYTES + 100)
        self.protocol.feed(junk + b"\n")
        self.assertEqual(1, len(self._protocol_errors()))
        # 超长帧之后协议恢复同步
        self.protocol.feed(b'{"type":"ACK","key":"speed_kp","value":1.0}\n')
        self.assertEqual([("speed_kp", 1.0)], self.acks)

    def test_unterminated_buffer_over_limit_is_discarded(self):
        # 无换行的长流：达到上限即整体丢弃并重新同步
        self.protocol.feed(b"no-newline-data-" * (MAX_FRAME_BYTES // 16 + 1))
        self.assertEqual(1, len(self._protocol_errors()))
        self.assertEqual(0, len(self.protocol.buffer), "超限缓冲应被清空以释放内存")
        # 丢弃后新数据从空缓冲重新累积，正常帧仍可解析
        self.protocol.feed(b'{"type":"TEL","data":{"battery":11.5}}\n')
        self.assertEqual(1, len(self.telemetry))

    def test_error_snippet_is_truncated(self):
        from core.protocol import ERROR_LOG_MAX

        junk = b"z" * (MAX_FRAME_BYTES + 500)
        self.protocol.feed(junk + b"\n")
        errs = self._protocol_errors()
        self.assertEqual(1, len(errs))
        self.assertLessEqual(len(errs[0]["line"]), ERROR_LOG_MAX + 10)

    # -- 分块 UTF-8 -----------------------------------------------------

    def test_multibyte_utf8_split_across_feed_chunks_parses(self):
        line = '{"type":"TEL","data":{"name":"赛道测试"}}\n'.encode("utf-8")
        cut = 18  # 落在某个中文字节的中间
        self.protocol.feed(line[:cut])
        self.assertEqual(0, len(self.telemetry))
        self.protocol.feed(line[cut:])
        self.assertEqual(1, len(self.telemetry))
        self.assertEqual("赛道测试", self.telemetry[0]["name"])


if __name__ == "__main__":
    unittest.main()
