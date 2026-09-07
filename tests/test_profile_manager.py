"""参数方案页与实验档案页的安全回归测试（P1-5）。

profile_manager：路径逃逸清洗、路径校验、同名覆盖确认。
experiment_history：删除必须二次确认。
"""

import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CAR_LAB"))

from PySide6.QtWidgets import QApplication, QMessageBox

from core.bus import DataBus


class DummyTransport:
    kind = "sim"
    connected = False

    def command(self, *_a, **_k):
        pass

    def set_param(self, *_a, **_k):
        pass

    def get_param(self, *_a, **_k):
        pass

    def disconnect(self):
        pass


class ProfileManagerSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _make_page(self):
        import ui.profile_manager as pm_module

        config = {
            "vehicle": {"id": "t1", "display_name": "测试车"},
            "parameters": [{"key": "speed_kp", "label": "速度 Kp"}],
        }
        with unittest.mock.patch("ui.profile_manager.ROOT", Path(self._tmp.name)):
            page = pm_module.ProfileManager(DataBus(), DummyTransport(), config)
        return page

    def test_sanitize_strips_path_separators(self):
        import ui.profile_manager as pm_module

        page = self._make_page()
        self.assertEqual("profile", pm_module.ProfileManager._sanitize_profile_name(page, ""))
        self.assertEqual(".._.._escape", pm_module.ProfileManager._sanitize_profile_name(page, "../../escape"))
        self.assertEqual("a_b", pm_module.ProfileManager._sanitize_profile_name(page, "a/b"))
        # 反斜杠与冒号都是路径分隔/盘符成分，逐字符替换
        self.assertEqual("c__d", pm_module.ProfileManager._sanitize_profile_name(page, "c:\\d"))

    def test_save_with_traversal_name_stays_inside_profiles_dir(self):
        import ui.profile_manager as pm_module

        page = self._make_page()
        page.values = {"speed_kp": 1.5}
        page.name.setText("../../escape")
        with unittest.mock.patch(
            "ui.profile_manager.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ) as ask:
            page._save()
        # 参数完整 + 无同名文件 → 应零弹窗直接保存
        self.assertEqual(0, ask.call_count)
        saved = list((Path(self._tmp.name) / "profiles" / "t1").glob("*.yaml"))
        self.assertEqual(1, len(saved))
        self.assertEqual(".._.._escape.yaml", saved[0].name)
        # 清洗后必须仍落在 profiles 目录内
        self.assertTrue(saved[0].resolve().is_relative_to(
            (Path(self._tmp.name) / "profiles" / "t1").resolve()))

    def test_overwrite_requires_confirmation(self):
        import ui.profile_manager as pm_module

        page = self._make_page()
        page.values = {"speed_kp": 1.0}
        page.name.setText("stable")
        # 第一次保存：无同名，仅未回读确认
        with unittest.mock.patch(
            "ui.profile_manager.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._save()
        profile_dir = Path(self._tmp.name) / "profiles" / "t1"
        first = (profile_dir / "stable.yaml").read_text(encoding="utf-8")

        # 拒绝覆盖：弹覆盖确认（1 次），文件保持不变
        page.values = {"speed_kp": 9.9}
        with unittest.mock.patch(
            "ui.profile_manager.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ) as ask:
            page._save()
        self.assertEqual(1, ask.call_count, "同名存在时必须弹覆盖确认")
        self.assertEqual(first, (profile_dir / "stable.yaml").read_text(encoding="utf-8"))


class ExperimentHistoryDeleteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_page(self, store):
        import ui.experiment_history as eh_module

        with unittest.mock.patch("ui.experiment_history.HistoryStore", return_value=store):
            return eh_module.ExperimentHistoryPage(DataBus(), DummyTransport(), {})

    def test_delete_requires_confirmation_and_aborts_on_no(self):
        store = unittest.mock.Mock()
        store.list.return_value = []
        store.get.return_value = {"samples": []}
        page = self._make_page(store)
        page.current_id = 42
        with unittest.mock.patch(
            "ui.experiment_history.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ) as ask:
            page._delete()
        ask.assert_called_once()
        store.delete.assert_not_called()

    def test_delete_confirmed_calls_store(self):
        store = unittest.mock.Mock()
        store.list.return_value = []
        store.get.return_value = {"samples": []}
        page = self._make_page(store)
        page.current_id = 42
        with unittest.mock.patch(
            "ui.experiment_history.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._delete()
        store.delete.assert_called_once_with(42)


if __name__ == "__main__":
    unittest.main()
