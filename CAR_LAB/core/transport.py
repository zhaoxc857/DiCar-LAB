import json
import math
import socket
import time
from collections import deque
from typing import TypedDict
from PySide6.QtCore import QObject, QTimer, QThread, Signal, Slot

try:
    import serial
except Exception:
    serial = None

from core.angle import wrap_deg
from core.ble_transport import BleLink, scan_ble_devices
from core.sim_plant import CustomLoop, HeadingLoop, SpeedLoop
from core.slcan import CanAdapter
from core.version import VERSION


class _ParamOp(TypedDict):
    kind: str
    key: str
    value: float | None
    seq: int
    retry: int
    sent_at: float


class SerialWorker(QObject):
    """Owns the serial port on a worker thread.

    Opening a Bluetooth SPP COM port blocks for seconds inside Windows;
    doing that on the GUI thread froze the whole app. The worker opens
    the port and then reads on a timer inside its own event loop, so a
    queued close_port() can always be processed between reads.
    """

    opened = Signal(bool, str, int)
    rx = Signal(bytes, int)
    write_error = Signal(str)
    closed = Signal()

    def __init__(self):
        super().__init__()
        self._serial = None
        self._timer = None
        self._generation = 0

    @Slot(str, int, int)
    def open_port(self, port, baud, generation):
        self._generation = generation
        try:
            if serial is None:
                raise RuntimeError("未安装 pyserial")
            self._serial = serial.Serial(port, int(baud), timeout=0, write_timeout=0.2)
        except Exception as e:
            self._serial = None
            self.opened.emit(False, str(e), generation)
            return
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._read_once)
        self._timer.start(15)
        self.opened.emit(True, port, generation)

    @Slot()
    def _read_once(self):
        if self._serial is None:
            return
        try:
            waiting = self._serial.in_waiting
            if waiting:
                data = self._serial.read(waiting)
                if data:
                    self.rx.emit(bytes(data), self._generation)
        except Exception as e:
            self._teardown()
            self.opened.emit(False, str(e), self._generation)

    @Slot()
    def close_port(self):
        self._teardown()

    @Slot(bytes)
    def write(self, data):
        if self._serial is None:
            return
        try:
            self._serial.write(data)
        except Exception as e:
            # 发送失败必须可见：计入市诊断页的 TX 失败计数（端口被占用/拔出等）。
            self.write_error.emit(str(e))

    def _teardown(self):
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
            self._serial = None
            self.closed.emit()


def _virtual_track_curvature(progress: float) -> float:
    """Signed virtual curvature for simulator corner-analysis demos.

    Straight sections are exactly zero; four smooth corners alternate left/right.
    The exact value is illustrative rather than a physical track model.
    """
    p = float(progress) % 1.0
    sections = [
        (0.10, 0.22, 0.34),
        (0.34, 0.48, -0.46),
        (0.60, 0.74, 0.28),
        (0.84, 0.96, -0.38),
    ]
    for start, end, amplitude in sections:
        if start <= p <= end:
            phase = (p - start) / (end - start)
            return amplitude * math.sin(math.pi * phase)
    return 0.0


class TransportManager(QObject):
    # queued to the serial worker thread
    _serial_open_sig = Signal(str, int, int)
    _serial_close_sig = Signal()
    _serial_write_sig = Signal(bytes)

    def __init__(self, bus, protocol, config):
        super().__init__()
        self.bus = bus
        self.protocol = protocol
        self.config = config
        self.kind = None
        self.serial_obj = None
        self.sock = None
        self.ble_link = BleLink()
        self.connected = False
        self._serial_generation = 0
        self._serial_meta = ("串口", "", 0)
        self._can: CanAdapter | None = None
        self._renew_hello_at = 0.0
        self._serial_thread = QThread()
        self._serial_thread.setObjectName("serial-worker")
        self._serial_worker = SerialWorker()
        self._serial_worker.moveToThread(self._serial_thread)
        self._serial_thread.start()
        self._serial_open_sig.connect(self._serial_worker.open_port)
        self._serial_close_sig.connect(self._serial_worker.close_port)
        self._serial_write_sig.connect(self._serial_worker.write)
        self._serial_worker.opened.connect(self._on_serial_opened)
        self._serial_worker.rx.connect(self._on_serial_rx)
        self._serial_worker.write_error.connect(self._on_serial_write_error)
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll)
        self.poll_timer.start(10)
        self.sim_timer = QTimer(self)
        self.sim_timer.timeout.connect(self._sim_tick)
        self.sim_dt = 0.02
        self.sim = self._new_sim_state()
        self.sim_plant_config = {}
        self.sim_loops = self._new_sim_loops()
        self._last_sim_tel = 0.0
        self.param_cache = {}
        self._param_seq = 0
        self._param_inflight: _ParamOp | None = None
        self._param_set_pending = {}
        self._param_set_order = deque()
        self._param_get_pending = deque()
        self._param_get_set = set()
        self._param_timeout_s = 0.60
        self._param_max_retries = 3
        self._param_backoff_until = 0.0
        self.bus.ack_detail.connect(self._handle_ack_detail)

    def _new_sim_loops(self):
        cfg = self.sim_plant_config or {}
        return {
            "speed": SpeedLoop(cfg.get("speed"), self.sim_dt),
            "heading": HeadingLoop(cfg.get("heading"), self.sim_dt),
            "custom": CustomLoop(cfg.get("custom"), self.sim_dt),
        }

    def _sync_sim_gains(self):
        p = self.sim["params"]
        loops = self.sim_loops
        loops["speed"].set_gains(p["speed_kp"], p["speed_ki"], p["speed_kd"])
        loops["heading"].set_gains(
            (p["heading_kp"], p["heading_ki"], p["heading_kd"]),
            (p["yaw_rate_kp"], p["yaw_rate_ki"], p["yaw_rate_kd"]),
        )
        loops["custom"].set_gains(p["custom_kp"], p["custom_ki"], p["custom_kd"])

    def _new_sim_state(self):
        return {
            "t": 0.0,
            "n": 0,
            "target_rpm": 0.0,
            "actual_rpm": 0.0,
            "speed": 0.0,
            "motor_pwm": 0.0,
            "target_yaw": 0.0,
            "yaw": 0.0,
            "target_yaw_rate": 0.0,
            "gyro_z": 0.0,
            "steering_output": 0.0,
            "battery": 12.4,
            "left_current": 0.0,
            "right_current": 0.0,
            "left_rpm": 0.0,
            "right_rpm": 0.0,
            "left_encoder": 0.0,
            "right_encoder": 0.0,
            "track_progress": 0.0,
            "lap_index": 0,
            "custom_target": 0.0,
            "custom_feedback": 0.0,
            "custom_output": 0.0,
            "custom_i": 0.0,
            # 麦克纳姆轮全向底盘：目标(cmd) / 实际(vx,vy,wz) 与四轮编码器累计
            "cmd_vx": 0.0, "cmd_vy": 0.0, "cmd_wz": 0.0,
            "vx": 0.0, "vy": 0.0, "wz": 0.0,
            "fl_encoder": 0.0, "fr_encoder": 0.0, "rl_encoder": 0.0, "rr_encoder": 0.0,
            "params": {
                "speed_kp": 0.85, "speed_ki": 0.10, "speed_kd": 0.01,
                "heading_kp": 2.4, "heading_ki": 0.0, "heading_kd": 0.12,
                "yaw_rate_kp": 0.85, "yaw_rate_ki": 0.06, "yaw_rate_kd": 0.01,
                "left_motor_kp": 1.0, "left_motor_ki": 0.1, "left_motor_kd": 0.0,
                "right_motor_kp": 1.0, "right_motor_ki": 0.1, "right_motor_kd": 0.0,
                "custom_kp": 1.2, "custom_ki": 0.08, "custom_kd": 0.0,
                "vx_kp": 1.2, "vx_ki": 0.15, "vx_kd": 0.02,
                "vy_kp": 1.2, "vy_ki": 0.15, "vy_kd": 0.02,
                "wz_kp": 0.9, "wz_ki": 0.08, "wz_kd": 0.01,
            },
            "speed_i": 0.0,
            "yaw_i": 0.0,
            "rate_i": 0.0,
        }

    def _start_session(self, label):
        self.connected = True
        self.bus.connection.emit(True, label)
        self._hello()
        self._service_param_queue()

    def _hello(self):
        compact = self.kind == "can" or (self.kind == "serial" and self._serial_meta[2] <= 9600)
        self._renew_hello_at = time.monotonic() + 5.0
        self.send_obj({"type": "HELLO", "version": "1.4", "compact": compact})

    def connect_sim(self):
        self.disconnect()
        self.kind = "sim"
        self.sim = self._new_sim_state()
        if self.config.get("transport", {}).get("type") == "sim":
            for param in self.config.get("parameters", []):
                if param.get("key") and isinstance(param.get("default"), (int, float)):
                    self.sim["params"][param["key"]] = float(param["default"])
        self.sim_loops = self._new_sim_loops()
        self._sync_sim_gains()
        self.sim_timer.start(int(self.sim_dt * 1000))
        self._start_session("仿真车已连接")

    def scan_ble(self, timeout=4.0):
        return scan_ble_devices(timeout)

    def connect_ble(self, address, write_uuid, notify_uuid, auto_reconnect=True):
        self.disconnect()
        self.kind = "ble"
        try:
            self.ble_link.start(address, write_uuid, notify_uuid, auto_reconnect=auto_reconnect)
        except Exception:
            self.ble_link.stop()
            self.kind = None
            self.connected = False
            raise
        self._start_session(f"BLE {address}")

    def connect_serial(self, port, baud, label="串口"):
        """Asynchronously open the port on the worker thread.

        Bluetooth SPP ports can block for many seconds inside the OS;
        everything here returns immediately and the result arrives via
        the opened signal, keeping the GUI responsive.
        """
        self._open_serial(port, baud, label)

    def connect_can(self, port, bitrate=500000, baud=115200):
        self._open_serial(port, baud, "CAN", CanAdapter(bitrate))

    def _open_serial(self, port, baud, label, adapter=None):
        self.disconnect()
        if serial is None:
            raise RuntimeError("未安装 pyserial")
        self._serial_generation += 1
        self._can = adapter
        self.kind = "can" if adapter is not None else "serial"
        self._serial_meta = (label, port, int(baud))
        self.bus.connection.emit(False, f"{label} {port} 连接中…")
        self._serial_open_sig.emit(port, int(baud), self._serial_generation)

    def _on_serial_opened(self, ok, message, generation):
        if generation != self._serial_generation:
            return
        if ok:
            if self._can is not None:
                self._serial_write_sig.emit(self._can.start())
                return
            label, port, baud = self._serial_meta
            self._start_session(f"{label} {port} @ {baud}")
        else:
            self.disconnect(f"连接失败: {message}")

    def _on_serial_rx(self, data, generation):
        if generation != self._serial_generation:
            return
        adapter = self._can
        if adapter is not None:
            try:
                for raw in adapter.feed(data, self._serial_write_sig.emit):
                    self.protocol.feed(raw)
                if adapter.ready and not self.connected and self._can is adapter:
                    self._start_session(f"CAN {self._serial_meta[1]} · {adapter.bitrate // 1000} kbit/s")
            except ValueError as exc:
                self.bus.tx_error.emit(str(exc))
                self.disconnect(str(exc))
        elif self.kind == "serial":
            self.protocol.feed(data)

    def _on_serial_write_error(self, message):
        self.bus.tx_error.emit(str(message))

    def shutdown(self):
        self.disconnect()
        self._serial_thread.quit()
        self._serial_thread.wait(2000)

    def connect_tcp(self, host, port):
        self.disconnect()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(2.0)
        s.connect((host, int(port)))
        s.setblocking(False)
        self.sock = s
        self.kind = "tcp"
        self._start_session(f"TCP {host}:{port}")

    # Public transport API, distinct from QObject's signal-disconnect overloads.
    def disconnect(self, reason="已断开"):  # ty: ignore[incompatible-method-override]
        """断开当前链路。参数缓存与队列只在「真正曾连接」时清理：
        离线时排队的 set_param 必须在随后的 connect_* 中自动下发。"""
        self.sim_timer.stop()
        self.protocol.reset()
        opening = self.kind in ("serial", "can") and not self.connected
        if self.kind in ("serial", "can"):
            self._serial_generation += 1
            if self._can is not None and self._can.ready:
                self._serial_write_sig.emit(b"C\r")
            self._can = None
            self._serial_close_sig.emit()
        if self.sock is not None:
            try: self.sock.close()
            except Exception: pass
        if self.kind == "ble" or self.ble_link.thread is not None:
            try: self.ble_link.stop()
            except Exception: pass
        self.sock = None
        was = self.connected
        self.connected = False
        self.kind = None
        if was:
            self.reset_param_state()
        if was or opening:
            self.bus.connection.emit(False, str(reason))

    def reset_param_state(self):
        """清空参数缓存与待发/在飞队列（断开或切换车型时调用）。"""
        self.param_cache = {}
        self._param_set_pending = {}
        self._param_set_order = deque()
        self._param_get_pending = deque()
        self._param_get_set = set()
        self._param_inflight = None
        self._param_backoff_until = 0.0

    def send_obj(self, obj):
        if not self.connected:
            self.bus.event.emit("transport_error", {"message": "尚未连接车辆"})
            return
        raw = self.protocol.encode(obj)
        if self.kind == "sim":
            self._sim_receive(obj)
        elif self.kind == "serial":
            self._serial_write_sig.emit(raw)
        elif self.kind == "can" and self._can is not None:
            try:
                self._serial_write_sig.emit(self._can.encode(raw))
            except ValueError as exc:
                self.bus.tx_error.emit(str(exc))
        elif self.kind == "tcp" and self.sock is not None:
            try:
                self.sock.sendall(raw)
            except BlockingIOError as e:
                self.bus.tx_error.emit(f"TCP 发送失败: {e}")
            except OSError as e:
                # 对端 RST / 链路掉线：必须翻转连接状态，而不是留下「假连接」
                self.bus.tx_error.emit(f"TCP 发送失败: {e}")
                self.disconnect(f"TCP 连接异常: {e}")
        elif self.kind == "ble":
            self.ble_link.send(raw)

    def set_param(self, key, value):
        key = str(key); value = float(value)
        if not math.isfinite(value):
            raise ValueError("参数必须为有限数值")
        old = self.param_cache.get(key, "?")
        self.param_cache[key] = value
        self.bus.parameter_changed.emit(key, old, value)
        self._param_set_pending[key] = value
        if key not in self._param_set_order:
            self._param_set_order.append(key)
        self.bus.parameter_sync.emit({
            "key": key, "value": value, "state": "queued",
            "seq": None, "retry": 0, "message": "已进入参数发送缓冲区"
        })
        self._service_param_queue()

    def _handle_ack_detail(self, detail):
        op = self._param_inflight
        if not op:
            return
        key = str(detail.get("key", ""))
        seq = detail.get("seq")
        if key != op["key"] or (seq is not None and str(seq) != str(op["seq"])):
            return
        # A newer value is already queued. An old ACK cannot confirm or
        # overwrite it, and there is no need to retry the obsolete value.
        if key in self._param_set_pending:
            self._param_inflight = None
            self._service_param_queue()
            return
        value = detail.get("value")
        if value is None and op["kind"] == "SET":
            value = op["value"]  # older firmware may send a bare successful ACK
        try:
            actual = float(value) if value is not None else math.nan
        except (TypeError, ValueError, OverflowError):
            actual = math.nan
        if not detail.get("ok", True) or not math.isfinite(actual):
            self.bus.parameter_sync.emit({
                "key": op["key"], "value": op.get("value"), "state": "retry",
                "seq": op["seq"], "retry": op["retry"], "message": str(detail.get("error") or "MCU 拒绝或回读无效")
            })
            self._retry_or_defer()
            return
        desired = op["value"]
        if desired is not None and not math.isclose(actual, desired, rel_tol=1e-5, abs_tol=1e-6):
            self.bus.parameter_sync.emit({
                "key": key, "value": desired, "actual": actual,
                "state": "mismatch", "seq": op["seq"], "retry": op["retry"],
                "message": "ACK回读值与目标值不一致"
            })
            self._retry_or_defer()
            return
        self.param_cache[key] = actual
        self._param_inflight = None
        self._param_backoff_until = 0.0
        self.bus.parameter_sync.emit({
            "key": key, "value": actual, "state": "acked",
            "seq": op["seq"], "retry": op["retry"], "message": "MCU已确认"
        })
        self._service_param_queue()

    def _next_param_seq(self):
        self._param_seq = (self._param_seq + 1) & 0xFFFFFFFF
        if self._param_seq == 0: self._param_seq = 1
        return self._param_seq

    def _send_inflight(self):
        op=self._param_inflight
        if not op or not self.connected: return
        obj={"type":op["kind"],"key":op["key"],"seq":op["seq"]}
        if op["kind"]=="SET": obj["value"]=op["value"]
        op["sent_at"]=time.monotonic()
        self.bus.parameter_sync.emit({
            "key":op["key"],"value":op.get("value"),"state":"sending",
            "seq":op["seq"],"retry":op["retry"],"message":f'{op["kind"]} 已发送，等待 ACK'
        })
        self.send_obj(obj)

    def _start_next_param_op(self):
        if self._param_inflight or not self.connected or time.monotonic() < self._param_backoff_until: return
        while self._param_set_order:
            key=self._param_set_order.popleft()
            if key not in self._param_set_pending: continue
            val=self._param_set_pending.pop(key)
            self._param_inflight={"kind":"SET","key":key,"value":val,"seq":self._next_param_seq(),"retry":0,"sent_at":0.0}
            self._send_inflight(); return
        while self._param_get_pending:
            key=self._param_get_pending.popleft()
            self._param_get_set.discard(key)
            if key in self._param_set_pending:
                self._param_get_pending.append(key); self._param_get_set.add(key); return
            self._param_inflight={"kind":"GET","key":key,"value":None,"seq":self._next_param_seq(),"retry":0,"sent_at":0.0}
            self._send_inflight(); return

    def _retry_or_defer(self):
        op=self._param_inflight
        if not op: return
        if op["key"] in self._param_set_pending:
            self._param_inflight = None
            self._service_param_queue()
            return
        if op["retry"] < self._param_max_retries:
            op["retry"] += 1
            self._send_inflight()
            return
        if op["kind"]=="SET":
            self._param_set_pending[op["key"]]=op["value"]
            if op["key"] not in self._param_set_order: self._param_set_order.append(op["key"])
        else:
            if op["key"] not in self._param_get_set:
                self._param_get_pending.append(op["key"]); self._param_get_set.add(op["key"])
        self.bus.parameter_sync.emit({
            "key":op["key"],"value":op.get("value"),"state":"deferred",
            "seq":op["seq"],"retry":op["retry"],"message":"ACK超时，保留在缓冲区，稍后自动重试"
        })
        self._param_inflight=None
        self._param_backoff_until=time.monotonic()+1.0
        self._service_param_queue()

    def _service_param_timeout(self):
        op=self._param_inflight
        if op and self.connected and time.monotonic()-op["sent_at"] >= self._param_timeout_s:
            self.bus.parameter_sync.emit({
                "key":op["key"],"value":op.get("value"),"state":"timeout",
                "seq":op["seq"],"retry":op["retry"],"message":"等待 ACK 超时"
            })
            self._retry_or_defer()

    def _service_param_queue(self):
        self._start_next_param_op()

    def get_param(self, key):
        key=str(key)
        if key not in self._param_get_set:
            self._param_get_pending.append(key); self._param_get_set.add(key)
            self.bus.parameter_sync.emit({
                "key":key,"value":None,"state":"queued","seq":None,"retry":0,
                "message":"读取请求已进入参数缓冲区"
            })
        self._service_param_queue()

    def command(self, key, value):
        self.send_obj({"type": "CMD", "key": str(key), "value": value})

    def _poll(self):
        if self._can and not self._can.ready and 0 < self._can.deadline <= time.monotonic():
            self.disconnect("SLCAN 适配器初始化超时")
            return
        self._service_param_timeout()
        self._service_param_queue()
        # BLE events must be polled even during a reconnect period where connected=False.
        if self.kind == "ble":
            for event, message in self.ble_link.poll_events():
                if event == "connected":
                    if not self.connected:
                        self._start_session(message)
                elif event in ("disconnected", "reconnecting"):
                    self.protocol.reset()
                    self.connected = False
                    self.bus.connection.emit(False, message)
                elif event == "error":
                    self.bus.event.emit("transport_error", {"message": message})
            for chunk in self.ble_link.poll_rx():
                if self.connected:
                    self.protocol.feed(chunk)
        if not self.connected:
            return
        if self.protocol.hello.get("compact") is True and time.monotonic() >= self._renew_hello_at:
            self._hello()
        try:
            if self.kind == "tcp" and self.sock:
                try:
                    data = self.sock.recv(65536)
                    if data:
                        self.protocol.feed(data)
                    else:
                        # recv 返回空字节：对端已关闭连接
                        self.disconnect("TCP 对端已关闭")
                        return
                except BlockingIOError:
                    pass
                except OSError as e:
                    # ConnectionResetError / 网络掉线等异常关闭：同样翻转为已断开
                    self.disconnect(f"TCP 连接异常: {e}")
                    return
        except Exception as e:
            self.bus.event.emit("transport_error", {"message": str(e)})

    def _emit_sim_obj(self, obj):
        raw = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self.protocol.feed(raw)

    def _sim_receive(self, obj):
        typ = obj.get("type")
        key = str(obj.get("key", ""))
        value = obj.get("value")
        if typ == "HELLO":
            labels = {p.get("key"): p.get("label", p.get("key")) for p in self.config.get("parameters", [])}
            self._emit_sim_obj({
                "type": "HELLO", "version": "1.4", "firmware": f"sim-{VERSION}",
                "vehicle": self.config.get("vehicle", {}).get("id", "sim"),
                "parameters": {k: {"default": v, "label": labels.get(k, k)} for k, v in self.sim["params"].items()},
            })
        elif typ == "SET":
            self.sim["params"][key] = float(value)
            self._sync_sim_gains()
            self._emit_sim_obj({"type": "ACK", "key": key, "value": float(value), "seq": obj.get("seq"), "ok": True})
        elif typ == "GET":
            val = self.sim["params"].get(key, 0.0)
            self._emit_sim_obj({"type": "ACK", "key": key, "value": val, "seq": obj.get("seq"), "ok": True})
        elif typ == "CMD":
            if key in ("target_rpm", "speed_target_rpm"):
                self.sim["target_rpm"] = float(value)
            elif key.endswith("_rpm_target"):
                self.sim["target_rpm"] = float(value)
            elif key in ("target_yaw", "heading_target"):
                self.sim["target_yaw"] = wrap_deg(float(value))
            elif key == "custom_target":
                self.sim["custom_target"] = float(value)
            elif key in ("cmd_vx", "cmd_vy", "cmd_wz"):
                self.sim[key] = float(value)
            elif key == "save_parameters":
                pass
            elif key == "emergency_stop":
                self.sim["target_rpm"] = 0.0
                self.sim["motor_pwm"] = 0.0
                # 闭环状态被 reset 后，目标也必须一并归零，否则航向/自定义环会带着旧目标提前起步
                self.sim["target_yaw"] = 0.0
                self.sim["custom_target"] = 0.0
                self.sim["cmd_vx"] = self.sim["cmd_vy"] = self.sim["cmd_wz"] = 0.0
                for loop in self.sim_loops.values():
                    loop.reset()
            elif key.endswith("motor"):
                self.sim["motor_pwm"] = float(value)
            self._emit_sim_obj({"type": "ACK", "key": key, "value": value})

    def _sim_tick(self):
        s = self.sim
        p = s["params"]
        dt = self.sim_dt
        loops = self.sim_loops
        s["t"] += dt

        sp = loops["speed"].step(s["target_rpm"], None, dt)
        speed_err = sp["speed_error"]
        s["actual_rpm"] = sp["actual_rpm"]
        s["motor_pwm"] = sp["motor_pwm"]
        s["speed_i"] = sp["speed_i"]
        s["speed"] = s["actual_rpm"] * 0.0032

        speed_factor = 1.0 + max(0.0, abs(s["speed"]) - 1.0) * 0.16
        hd = loops["heading"].step(s["target_yaw"], None, dt, speed_factor)
        e_yaw = hd["yaw_error"]
        s["target_yaw_rate"] = hd["target_yaw_rate"]
        s["steering_output"] = hd["steering_output"]
        s["gyro_z"] = hd["gyro_z"]
        s["yaw"] = hd["yaw"]
        s["yaw_i"] = hd["yaw_i"]
        s["rate_i"] = hd["rate_i"]

        cu = loops["custom"].step(s["custom_target"], None, dt)
        custom_err = cu["custom_error"]
        s["custom_output"] = cu["custom_output"]
        s["custom_feedback"] = cu["custom_feedback"]
        s["custom_i"] = cu["custom_i"]

        s["left_rpm"] = s["actual_rpm"] - s["steering_output"] * 0.55
        s["right_rpm"] = s["actual_rpm"] + s["steering_output"] * 0.55
        s["left_encoder"] += s["left_rpm"] / 60.0 * 1024.0 * dt
        s["right_encoder"] += s["right_rpm"] / 60.0 * 1024.0 * dt
        load = abs(s["motor_pwm"]) / 100.0
        s["left_current"] = 0.25 + 2.0 * load + abs(s["steering_output"]) * 0.003
        s["right_current"] = 0.24 + 1.9 * load + abs(s["steering_output"]) * 0.003
        s["battery"] = max(10.0, 12.4 - 0.85 * load - 0.10 * abs(s["steering_output"]) / 100.0)
        battery_raw = int(max(0, min(4095, (s["battery"] / 4.0) / 3.3 * 4095)))

        # lightweight virtual track: 0..1 progress, one-sample lap_trigger pulse
        prev_progress = s["track_progress"]
        s["track_progress"] = (s["track_progress"] + abs(s["speed"]) * dt / 18.0) % 1.0
        lap_trigger = 1 if s["track_progress"] < prev_progress else 0
        if lap_trigger: s["lap_index"] += 1
        curvature = _virtual_track_curvature(s["track_progress"])
        tracking_error = 0.012 * math.sin(s["t"] * 2.3) + 0.0008 * abs(s["steering_output"])

        # 麦克纳姆轮全向底盘：cmd_* 目标一阶跟随出实际 Vx/Vy/Wz，再逆运动学到四轮。
        for axis, tau in (("vx", 0.18), ("vy", 0.18), ("wz", 0.14)):
            s[axis] += (s["cmd_" + axis] - s[axis]) * dt / tau
        vx, vy, wz = s["vx"], s["vy"], s["wz"]
        wz_rad = math.radians(wz)
        L = 0.30                      # 半轴距+半轮距之和 (lx+ly)，示意值
        k_rpm = 60.0 / (2 * math.pi * 0.03)   # 轮线速度(m/s) -> rpm，轮半径 0.03m
        fl_rpm = (vx - vy - wz_rad * L) * k_rpm
        fr_rpm = (vx + vy + wz_rad * L) * k_rpm
        rl_rpm = (vx + vy - wz_rad * L) * k_rpm
        rr_rpm = (vx - vy + wz_rad * L) * k_rpm
        max_rpm = 350.0
        for name, rpm in (("fl", fl_rpm), ("fr", fr_rpm), ("rl", rl_rpm), ("rr", rr_rpm)):
            s[name + "_encoder"] += rpm / 60.0 * 1024.0 * dt

        def _axis_out(axis, actual):
            err = s["cmd_" + axis] - actual
            return max(-100.0, min(100.0, p.get(axis + "_kp", 1.0) * err * 10.0))

        def _pwm(rpm):
            return max(-100.0, min(100.0, rpm / max_rpm * 100.0))

        def _cur(rpm):
            return round(0.30 + abs(rpm) / max_rpm * 2.2, 3)

        tel = {
            "target_rpm": round(s["target_rpm"], 3),
            "actual_rpm": round(s["actual_rpm"], 3),
            "speed_error": round(speed_err, 3),
            "motor_pwm": round(s["motor_pwm"], 3),
            "speed": round(s["speed"], 4),
            "target_yaw": round(s["target_yaw"], 3),
            "yaw": round(s["yaw"], 3),
            "yaw_error": round(e_yaw, 3),
            "target_yaw_rate": round(s["target_yaw_rate"], 3),
            "gyro_z": round(s["gyro_z"], 3),
            "steering_output": round(s["steering_output"], 3),
            "battery": round(s["battery"], 3),
            "battery_raw": battery_raw,
            "left_current": round(s["left_current"], 3),
            "right_current": round(s["right_current"], 3),
            "left_rpm": round(s["left_rpm"], 3),
            "right_rpm": round(s["right_rpm"], 3),
            "left_encoder": int(s["left_encoder"]),
            "right_encoder": int(s["right_encoder"]),
            "left_pwm": round(s["motor_pwm"] - s["steering_output"]*0.15, 3),
            "right_pwm": round(s["motor_pwm"] + s["steering_output"]*0.15, 3),
            # four-motor aliases keep the built-in four-wheel vehicle template usable
            "front_left_rpm": round(s["left_rpm"] * 1.01, 3),
            "rear_left_rpm": round(s["left_rpm"] * 0.99, 3),
            "front_right_rpm": round(s["right_rpm"] * 1.005, 3),
            "rear_right_rpm": round(s["right_rpm"] * 0.995, 3),
            "front_left_encoder": int(s["left_encoder"] * 1.01),
            "rear_left_encoder": int(s["left_encoder"] * 0.99),
            "front_right_encoder": int(s["right_encoder"] * 1.005),
            "rear_right_encoder": int(s["right_encoder"] * 0.995),
            "front_left_current": round(s["left_current"] * 1.02, 3),
            "rear_left_current": round(s["left_current"] * 0.98, 3),
            "front_right_current": round(s["right_current"] * 1.01, 3),
            "rear_right_current": round(s["right_current"] * 0.99, 3),
            "front_left_pwm": round(s["motor_pwm"] - s["steering_output"]*0.15, 3),
            "rear_left_pwm": round(s["motor_pwm"] - s["steering_output"]*0.15, 3),
            "front_right_pwm": round(s["motor_pwm"] + s["steering_output"]*0.15, 3),
            "rear_right_pwm": round(s["motor_pwm"] + s["steering_output"]*0.15, 3),
            "tracking_error": round(tracking_error, 5),
            "track_progress": round(s["track_progress"], 5),
            "curvature": round(curvature, 5),
            "lap_trigger": lap_trigger,
            "custom_target": round(s["custom_target"], 4),
            "custom_feedback": round(s["custom_feedback"], 4),
            "custom_error": round(custom_err, 4),
            "custom_output": round(s["custom_output"], 4),
        }
        # 麦轮遥测：底盘运动解算层 + 四轮 rpm/pwm/current/encoder
        tel.update({
            "target_vx": round(s["cmd_vx"], 4), "vx": round(vx, 4),
            "target_vy": round(s["cmd_vy"], 4), "vy": round(vy, 4),
            "target_wz": round(s["cmd_wz"], 3), "wz": round(wz, 3),
            "vx_error": round(s["cmd_vx"] - vx, 4), "vx_output": round(_axis_out("vx", vx), 3),
            "vy_error": round(s["cmd_vy"] - vy, 4), "vy_output": round(_axis_out("vy", vy), 3),
            "wz_error": round(s["cmd_wz"] - wz, 3), "wz_output": round(_axis_out("wz", wz), 3),
            "fl_rpm": round(fl_rpm, 2), "fr_rpm": round(fr_rpm, 2),
            "rl_rpm": round(rl_rpm, 2), "rr_rpm": round(rr_rpm, 2),
            "fl_pwm": round(_pwm(fl_rpm), 2), "fr_pwm": round(_pwm(fr_rpm), 2),
            "rl_pwm": round(_pwm(rl_rpm), 2), "rr_pwm": round(_pwm(rr_rpm), 2),
            "fl_current": _cur(fl_rpm), "fr_current": _cur(fr_rpm),
            "rl_current": _cur(rl_rpm), "rr_current": _cur(rr_rpm),
            "fl_encoder": int(s["fl_encoder"]), "fr_encoder": int(s["fr_encoder"]),
            "rl_encoder": int(s["rl_encoder"]), "rr_encoder": int(s["rr_encoder"]),
        })
        self._emit_sim_obj({"type": "TEL", "data": tel, "ts": round(s["t"] * 1000) & 0xFFFFFFFF, "n": s["n"]})
        s["n"] = (s["n"] + 1) & 0xFFFFFFFF
