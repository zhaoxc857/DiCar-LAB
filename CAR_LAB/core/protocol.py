import json
import time

from core.telemetry import TelemetryClock, expand_line1

# 最大帧长：损坏串口/错误固件/恶意 TCP/BLE 节点可能灌入无换行数据。
# 超过上限的未完成缓冲整体丢弃，避免内存无限增长；单行本身超过上限
# 也直接丢弃（不解析），直到下一换行恢复同步。
MAX_FRAME_BYTES = 8192
# 写入诊断页的协议错误帧只保留截断片段，避免诊断页被超长脏数据拖垮。
ERROR_LOG_MAX = 300


class JsonLineProtocol:
    def __init__(self, bus):
        self.bus = bus
        self.reset()

    def reset(self):
        self.buffer = bytearray()
        self.clock = TelemetryClock()
        self.hello = {}

    def encode(self, obj):
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        self.bus.tx_text.emit(text)
        return (text + "\n").encode("utf-8")

    def _protocol_error(self, text):
        snippet = text if len(text) <= ERROR_LOG_MAX else text[:ERROR_LOG_MAX] + "…（截断）"
        self.bus.event.emit("protocol_error", {"line": snippet})

    def feed(self, data: bytes):
        if not data:
            return
        self.buffer.extend(data)
        while b"\n" in self.buffer:
            line, _, rest = self.buffer.partition(b"\n")
            self.buffer = bytearray(rest)
            if len(line) > MAX_FRAME_BYTES:
                # 单帧超上限：丢弃并重同步（不解析，避免放大攻击成本）
                self._protocol_error(line.decode("utf-8", errors="replace"))
                continue
            line = line.strip()
            if not line:
                continue
            self._handle_line(line)
        # 无换行的残余缓冲超过上限：整体丢弃，重新从下一换行同步
        if len(self.buffer) > MAX_FRAME_BYTES:
            self._protocol_error(self.buffer.decode("utf-8", errors="replace"))
            self.buffer.clear()

    def _handle_line(self, line: bytes | bytearray):
        text = line.decode("utf-8", errors="replace")
        self.bus.rx_text.emit(text)
        try:
            obj = json.loads(text)
        except (ValueError, RecursionError):
            self._protocol_error(text)
            return
        if not isinstance(obj, dict):
            # 合法 JSON 但非对象：无 key/value 语义，明确拒绝而不是在
            # obj.get 处抛 AttributeError 打断协议循环。
            self._protocol_error(text)
            return
        typ = obj.get("type")
        if typ == "TEL":
            if "line1" in obj:
                d = expand_line1(obj["line1"])
                if d is None or "data" in obj:
                    self._protocol_error(text)
                    return
            else:
                d = obj.get("data")
            if isinstance(d, dict) and d:
                sample = self.clock.observe(obj.get("ts"), obj.get("n"), time.monotonic())
                if sample is not None:
                    self.bus.publish_telemetry(d, sample)
        elif typ == "HELLO":
            self.hello = obj
            self.bus.event.emit("HELLO", obj)
        elif typ == "ACK":
            detail = {
                "key": str(obj.get("key", "")),
                "value": obj.get("value"),
                "seq": obj.get("seq"),
                "ok": obj.get("ok", True) is True or obj.get("ok") == 1,
                "error": obj.get("error"),
                "raw": obj,
            }
            if detail["ok"]:
                self.bus.ack.emit(detail["key"], detail["value"])
            self.bus.ack_detail.emit(detail)
        else:
            self.bus.event.emit(str(typ or "message"), obj)
