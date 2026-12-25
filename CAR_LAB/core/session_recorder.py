"""Session recording and replay: JSONL files of {"t": seconds, "d": {...}}
lines under data_root()/recordings/, re-emitted on the telemetry bus so
every page (scope, corner analysis, diagnostics) runs against past data.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from core.paths import data_root

RECORDINGS_DIR = data_root() / "recordings"
MAX_LINES = 200_000  # 约 60MB 上限，达到后自动停止


def recordings_dir() -> Path:
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    return RECORDINGS_DIR


class SessionRecorder(QObject):
    """Subscribe-and-write recorder; one JSONL file per session."""

    stopped = Signal(str, int)  # path, lines

    def __init__(self, bus, parent=None):
        super().__init__(parent)
        self.bus = bus
        self._path = None
        self._file = None
        self._count = 0
        self._t0 = 0.0

    @property
    def recording(self) -> bool:
        return self._file is not None

    @property
    def count(self) -> int:
        return self._count

    def start(self) -> Path:
        if self._file is not None and self._path is not None:
            return self._path
        recordings_dir()
        stamp = time.strftime("%Y%m%d_%H%M%S")
        candidate = recordings_dir() / f"session_{stamp}.jsonl"
        # 同秒内停止再开始会撞同名文件：独占创建（x）+ 递增后缀兜底，
        # 绝不静默覆盖上一次录制（P2-2）。
        serial = 0
        while candidate.exists():
            serial += 1
            candidate = recordings_dir() / f"session_{stamp}_{serial:02d}.jsonl"
        self._path = candidate
        self._file = open(candidate, "x", encoding="utf-8")
        self._count = 0
        self._t0 = time.monotonic()
        self.bus.telemetry.connect(self._tel)
        return self._path

    def stop(self):
        if self._file is None:
            return None
        self.bus.telemetry.disconnect(self._tel)
        path, self._path = self._path, None
        self._file.close()
        self._file = None
        self.stopped.emit(str(path), self._count)
        return path

    def _tel(self, data: dict):
        if self._file is None:
            return
        self._file.write(json.dumps(
            {"t": round(max(0.0, self.bus.sample_time() - self._t0), 4), "d": data},
            ensure_ascii=False, separators=(",", ":"),
        ) + "\n")
        self._count += 1
        if self._count >= MAX_LINES:
            self.stop()


def load_recording(path) -> list:
    """Read a JSONL recording into [(t, dict)] sorted by t."""
    samples = []
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = obj.get("t")
            data = obj.get("d")
            if isinstance(t, (int, float)) and isinstance(data, dict):
                samples.append((float(t), data))
    samples.sort(key=lambda item: item[0])
    return samples


def samples_due(samples: list, cursor: int, elapsed: float, speed: float = 1.0):
    """Pure scheduler helper: indices of samples due by replay-time.

    Returns (new_cursor, [sample_dict...]). `elapsed` is wall seconds since
    play started; replay-time = elapsed * speed.
    """
    due = []
    while cursor < len(samples) and samples[cursor][0] <= elapsed * speed:
        due.append(samples[cursor][1])
        cursor += 1
    return cursor, due


class ReplayPlayer(QObject):
    """Real-time (with speed factor) re-emitter of a recording."""

    tick = Signal(dict)
    finished = Signal()

    def __init__(self, bus, parent=None):
        super().__init__(parent)
        self.bus = bus
        self.samples = []
        self.cursor = 0
        self.speed = 1.0
        # 回放时钟：_acc_playback 累计已推进的录制时间（含速度加权），
        # 暂停期间不走表。旧实现 pause/resume 都重置墙钟起点，恢复后会
        # 重复等待暂停点之前的时长（P2-1）。
        self._acc_playback = 0.0
        self._seg_start = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._pump)

    def load(self, samples: list):
        self.stop()
        self.samples = list(samples)
        self.cursor = 0

    @property
    def duration(self) -> float:
        return self.samples[-1][0] if self.samples else 0.0

    @property
    def playing(self) -> bool:
        return self._timer.isActive()

    def _playback_elapsed(self) -> float:
        """当前累计录制时间（秒，录制时间轴单位）。"""
        if self._timer.isActive():
            return self._acc_playback + (time.monotonic() - self._seg_start) * self.speed
        return self._acc_playback

    def play(self, speed: float = 1.0):
        if not self.samples:
            return
        self.speed = max(0.1, float(speed))
        if self._timer.isActive():
            # 变速重播等场景：先把本段增量并入累计，再开新段
            self._acc_playback = self._playback_elapsed()
        self._seg_start = time.monotonic()
        self._timer.start()

    def pause(self):
        if self._timer.isActive():
            self._acc_playback = self._playback_elapsed()
            self._timer.stop()

    def resume(self, speed: float | None = None):
        # 从暂停点续播：累计时钟保留，不再重复等待已播放时长
        if speed is not None:
            self.speed = max(0.1, float(speed))
        self.play(self.speed)

    def stop(self):
        self._timer.stop()
        self.cursor = 0
        self._acc_playback = 0.0

    def _pump(self):
        # +1e-6：吸收暂停/变速分段累计的浮点误差，避免恰好到期的样本在
        # 边界漏发（如 0.25 + (5.05-5.00) 实际得 0.2999999999999998）。
        elapsed = self._playback_elapsed() + 1e-6
        # elapsed 已是录制时间轴（含 speed 加权），samples_due 按 1x 对齐
        self.cursor, due = samples_due(self.samples, self.cursor, elapsed, 1.0)
        for data in due:
            self.tick.emit(data)
            self.bus.telemetry.emit(data)
        if self.cursor >= len(self.samples):
            self._timer.stop()
            self.finished.emit()
