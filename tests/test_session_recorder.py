import json
import os
import sys
import tempfile
import unittest
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from PySide6.QtWidgets import QApplication

from core.session_recorder import SessionRecorder, load_recording, samples_due
from core.bus import DataBus


class RecorderPureTests(unittest.TestCase):
    def test_samples_due_paces_by_speed_factor(self):
        samples = [(0.1, {"a": 1}), (0.2, {"a": 2}), (0.3, {"a": 3})]
        cursor, due = samples_due(samples, 0, 0.15, speed=1.0)
        self.assertEqual(1, cursor)
        self.assertEqual([{"a": 1}], due)
        # 2x 速度下 0.15s 墙钟 = 0.3s 回放时间，三条全部到期（含边界 0.3）
        cursor, due = samples_due(samples, 0, 0.15, speed=2.0)
        self.assertEqual(3, cursor)
        self.assertEqual([{"a": 1}, {"a": 2}, {"a": 3}], due)

    def test_load_recording_skips_broken_lines(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as handle:
            handle.write(json.dumps({"t": 0.5, "d": {"battery": 12.0}}) + "\n")
            handle.write("not-json\n")
            handle.write(json.dumps({"t": 1.5, "d": {"battery": 11.9}}) + "\n")
            path = handle.name
        try:
            samples = load_recording(path)
            self.assertEqual(2, len(samples))
            self.assertEqual(0.5, samples[0][0])
        finally:
            os.unlink(path)


class SessionRecorderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_record_write_stop_roundtrip(self):
        import unittest.mock

        bus = DataBus()
        recorder = SessionRecorder(bus)
        with tempfile.TemporaryDirectory() as tmp:
            with unittest.mock.patch(
                "core.session_recorder.recordings_dir",
                return_value=Path(tmp),
            ):
                path = recorder.start()
                bus.telemetry.emit({"battery": 12.0, "speed": 1.0, "name": "x"})
                bus.telemetry.emit({"battery": 11.9})
                out = recorder.stop()
            self.assertEqual(2, recorder.count)
            self.assertTrue(str(out).startswith(str(Path(tmp))))
            samples = load_recording(out)
            self.assertEqual(2, len(samples))
            self.assertEqual(12.0, samples[0][1]["battery"])


class ReplayPauseResumeTests(unittest.TestCase):
    """P2-1 回归防线：暂停恢复不得重复等待已播放时长。

    通过固定 time.monotonic 步进，验证回放时钟在暂停期间不走表。
    """

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_pause_resume_continues_from_paused_position(self):
        import unittest.mock

        from core.session_recorder import ReplayPlayer

        bus = DataBus()
        player = ReplayPlayer(bus)
        samples = [
            (0.1, {"a": 1}), (0.2, {"a": 2}),
            (0.3, {"a": 3}), (0.4, {"a": 4}),
        ]
        player.load(samples)
        emitted = []
        player.tick.connect(lambda d: emitted.append(d))

        clock = [0.0]
        with unittest.mock.patch(
            "core.session_recorder.time.monotonic",
            side_effect=lambda: clock[0],
        ):
            player.play(1.0)          # 段起点 wall=0.0
            clock[0] = 0.25
            player._pump()            # 回放 0.25 → 0.1/0.2 到期
            self.assertEqual(2, player.cursor)
            player.pause()            # acc 冻结在 0.25
            self.assertFalse(player.playing)
            clock[0] = 5.0            # 暂停期间墙钟大步前进
            player.resume(1.0)        # 从暂停点续播（不是从 0 重播）
            clock[0] = 5.05           # 恢复后仅过 0.05s
            player._pump()
            # 回放时间 = 0.25 + 0.05 = 0.30 → 0.3 到期，绝不重放 0.1/0.2
            self.assertEqual(3, player.cursor)
            self.assertEqual([{"a": 1}, {"a": 2}, {"a": 3}], emitted)

    def test_replay_finishes_when_clock_reaches_end(self):
        import unittest.mock

        from core.session_recorder import ReplayPlayer

        bus = DataBus()
        player = ReplayPlayer(bus)
        player.load([(0.1, {"a": 1}), (0.2, {"a": 2})])
        clock = [0.0]
        finished = []
        player.finished.connect(lambda: finished.append(True))
        with unittest.mock.patch(
            "core.session_recorder.time.monotonic",
            side_effect=lambda: clock[0],
        ):
            player.play(1.0)
            clock[0] = 0.5
            player._pump()
            self.assertEqual(2, player.cursor)
            self.assertTrue(finished, "时钟越过末帧应触发 finished")

    def test_two_starts_same_second_do_not_overwrite(self):
        """P2-2 回归防线：同秒停止再开始不得覆盖上一份录制。"""
        import unittest.mock

        bus = DataBus()
        recorder = SessionRecorder(bus)
        with tempfile.TemporaryDirectory() as tmp:
            with unittest.mock.patch(
                "core.session_recorder.recordings_dir",
                return_value=Path(tmp),
            ), unittest.mock.patch(
                "core.session_recorder.time.strftime",
                return_value="20260907_120000",
            ):
                first = recorder.start()
                recorder.stop()
                second = recorder.start()
                recorder.stop()
            self.assertNotEqual(first, second, "同秒两次录制必须落在不同文件")
            self.assertTrue(Path(first).is_file())
            self.assertTrue(Path(second).is_file())
            # 第二份带递增后缀而非覆盖同名文件
            self.assertEqual("session_20260907_120000.jsonl", Path(first).name)
            self.assertEqual("session_20260907_120000_01.jsonl", Path(second).name)


if __name__ == "__main__":
    unittest.main()
